#!/usr/bin/env bash
set -euo pipefail

die() {
  printf '%s\n' "$*" >&2
  exit 1
}

usage() {
  cat <<'EOF'
Usage: bash install-twenty.sh {build|install|status|logs|restart|stop} [primary|dev-a|dev-b|ci]
       bash install-twenty.sh reset {primary|dev-a|dev-b} --confirm
       bash install-twenty.sh destroy ci

Reset rebuilds the named local fixture from demo data. It clears its database,
Redis and file storage while preserving the pinned image and lane credentials.
Stop leaves the lane volumes intact.
CI requires TWENTY_E2E_SOURCE_SHA and TWENTY_E2E_JOB_ID (run ID-attempt).
EOF
}

action=${1:-help}
lane=${2:-primary}
case "$action" in
  help|-h|--help) usage; exit 0 ;;
  reset)
    [[ $# == 3 && $3 == --confirm ]] ||
      die 'Reset requires an explicit lane and --confirm.'
    ;;
  build|install|status|logs|restart|stop|destroy)
    [[ $# -le 2 ]] || die 'Unexpected argument. See --help.'
    ;;
  *) die 'Unknown action. See --help.' ;;
esac

case "$lane" in
  primary)
    port=13020
    workspace_id=20202020-1c25-4d02-bf25-6aeccf7ea419
    account=tim@apple.dev
    ;;
  dev-a)
    port=13021
    workspace_id=118052ea-118d-468b-a85a-8569dc445d2a
    account=jony.ive@apple.dev
    ;;
  dev-b)
    port=13022
    workspace_id=efcbf196-6636-4402-853d-91411945c581
    account=jane.austen@apple.dev
    ;;
  ci)
    port=13020
    workspace_id=20202020-1c25-4d02-bf25-6aeccf7ea419
    account=tim@apple.dev
    ;;
  *) die 'Unknown lane. Use primary, dev-a, or dev-b.' ;;
esac

revision=b83e68bc584ee3931b8da2827bb98a9eb8dd32c6
if [[ $lane == ci ]]; then
  revision=${TWENTY_E2E_SOURCE_SHA:?CI requires an exact source SHA}
  [[ $revision =~ ^[a-f0-9]{40}$ ]] || die 'Invalid CI source SHA.'
  [[ ${TWENTY_E2E_JOB_ID:-} =~ ^[0-9]+-[0-9]+$ ]] || die 'CI requires run ID and attempt.'
fi
image="twenty-e2e:$revision"
project="twenty-e2e-$lane"
host="$project.localhost"
if [[ $lane == ci ]]; then
  project="twenty-e2e-ci-$TWENTY_E2E_JOB_ID"
  host=localhost
fi
url="http://$host:$port"
installer_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
repo=$(git -C "$installer_dir" rev-parse --show-toplevel)
version_file=packages/twenty-server/src/engine/core-modules/upgrade/constants/twenty-current-version.constant.ts
app_version=$(git -C "$repo" show "$revision:$version_file" |
  sed -n "s/.*TWENTY_CURRENT_VERSION = '\([0-9.]*\)'.*/\1/p")
[[ $app_version =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || die 'Unable to read the pinned Twenty runtime version.'
state_root=${TWENTY_E2E_STATE_ROOT:-${XDG_STATE_HOME:-$HOME/.local/state}/twenty-e2e}
state="$state_root/$project"
owner_label=io.twenty.e2e.fixture-owner

case "$(uname -s)" in
  MINGW*|MSYS*) windows_cli=true; default_context=desktop-linux ;;
  *) windows_cli=false; default_context=default ;;
esac
context=${TWENTY_E2E_DOCKER_CONTEXT:-$default_context}

docker_local() {
  MSYS2_ARG_CONV_EXCL='*' docker --context "$context" "$@"
}

cli_path() {
  if "$windows_cli"; then
    cygpath -w "$1"
  else
    printf '%s\n' "$1"
  fi
}

docker_endpoint=$(docker_local context inspect --format '{{.Endpoints.docker.Host}}' "$context")
case "$docker_endpoint" in
  unix:///var/run/docker.sock|npipe:////./pipe/dockerDesktopLinuxEngine|npipe:////./pipe/docker_engine) ;;
  *) die 'Choose a local Docker context with TWENTY_E2E_DOCKER_CONTEXT.' ;;
esac
[[ $(docker_local info --format '{{.OSType}}') == linux ]] || die 'A local Linux Docker engine is required.'

ensure_image() {
  local labels
  local output_flags=()
  if [[ $lane == ci ]]; then output_flags=(--load); fi
  labels=$(docker_local image inspect --format '{{index .Config.Labels "org.opencontainers.image.revision"}} {{index .Config.Labels "org.opencontainers.image.version"}}' "$image" 2>/dev/null) || labels=''
  case "$labels" in
    "$revision $app_version") return ;;
    ''|"$revision "*) ;;
    *) die 'The local image tag has unexpected revision or version labels.' ;;
  esac

  git -C "$repo" archive --format=tar "$revision" |
    docker_local build "${output_flags[@]}" --progress=plain --platform linux/amd64 --target twenty \
      --build-arg "APP_VERSION=$app_version" \
      --label "org.opencontainers.image.revision=$revision" \
      --label "org.opencontainers.image.version=$app_version" --tag "$image" \
      --file packages/twenty-docker/twenty/Dockerfile -
}

if [[ $action == build ]]; then
  ensure_image
  docker_local image inspect --format 'Source image {{.Id}}' "$image"
  exit 0
fi

# Compose accepts interpolation overrides from the caller ahead of the lane file.
unset APP_SECRET PG_DATABASE_PASSWORD PG_DATABASE_NAME PG_DATABASE_USER \
  SERVER_URL TWENTY_FIXTURE_OWNER TWENTY_FIXTURE_PORT TWENTY_FIXTURE_IMAGE TWENTY_FIXTURE_WORKSPACE \
  COMPOSE_REMOVE_ORPHANS COMPOSE_ENV_FILES

umask 077
env_file="$state/fixture.env"
[[ $action != destroy || $lane == ci ]] || die 'Destroy is restricted to disposable CI fixtures.'
if [[ $lane == ci && $action == install && -f $env_file && ! -f $state/complete ]]; then
  die 'Interrupted CI fixture cannot be reused. Inspect it and destroy its owned resources.'
fi
if [[ $action != install && ! -f $env_file ]]; then
  die "Lane $lane has no installer state. Run install first."
fi
mkdir -p -- "$state"
[[ ! -L $state && ! -L $env_file ]] || die 'Refusing symbolic links for fixture state.'
mkdir -- "$state/lock" || die "Lane $lane is busy. Check for an active installer before clearing its lock."
trap 'rmdir -- "$state/lock"' EXIT

if [[ ! -f $env_file ]]; then
  app_secret=$(openssl rand -hex 32)
  db_password=$(openssl rand -hex 24)
  fixture_owner=$(openssl rand -hex 16)
  new_env=$(mktemp "$state/fixture.env.XXXXXX")
  cat >"$new_env" <<EOF
APP_SECRET=$app_secret
PG_DATABASE_PASSWORD=$db_password
TWENTY_FIXTURE_OWNER=$fixture_owner
TWENTY_FIXTURE_PORT=$port
TWENTY_FIXTURE_IMAGE=$image
TWENTY_FIXTURE_WORKSPACE=$workspace_id
SERVER_URL=$url
ENCRYPTION_KEY=
FALLBACK_ENCRYPTION_KEY=
DISABLE_DB_MIGRATIONS=
DISABLE_CRON_JOBS_REGISTRATION=
STORAGE_TYPE=LOCAL
STORAGE_S3_REGION=
STORAGE_S3_NAME=
STORAGE_S3_ENDPOINT=
STORAGE_S3_ACCESS_KEY_ID=
STORAGE_S3_SECRET_ACCESS_KEY=
EOF
  mv -- "$new_env" "$env_file"
fi
fixture_owner=$(sed -n 's/^TWENTY_FIXTURE_OWNER=//p' "$env_file")
[[ $fixture_owner =~ ^[a-f0-9]{32}$ ]] || die 'Invalid fixture ownership marker.'
grep -Fqx "TWENTY_FIXTURE_PORT=$port" "$env_file" &&
  grep -Fqx "SERVER_URL=$url" "$env_file" &&
  grep -Fqx "TWENTY_FIXTURE_IMAGE=$image" "$env_file" &&
  grep -Fqx "TWENTY_FIXTURE_WORKSPACE=$workspace_id" "$env_file" ||
  die 'The saved port, target URL, image or workspace does not match this lane.'

native_compose="$state/upstream-compose.yaml"
git -C "$repo" show "$revision:packages/twenty-docker/docker-compose.yml" >"$native_compose"

compose() {
  local extra=()
  if [[ $lane == ci ]]; then
    extra=(-f "$(cli_path "$installer_dir/compose.ci-fixture.yaml")")
  fi
  docker_local compose --project-name "$project" \
    --env-file "$(cli_path "$env_file")" \
    -f "$(cli_path "$native_compose")" \
    -f "$(cli_path "$installer_dir/compose.local-fixture.yaml")" "${extra[@]}" "$@"
}

assert_owner() {
  local kind=$1 resource=$2 owner
  owner=$(docker_local "$kind" inspect --format "{{index .Labels \"$owner_label\"}}" "$resource")
  [[ $owner == "$fixture_owner" ]] || die "Refusing foreign $kind: $resource"
}

check_resources() {
  local containers volumes networks resource owner
  containers=$(docker_local ps -aq --filter "label=com.docker.compose.project=$project")
  while IFS= read -r resource; do
    [[ -n $resource ]] || continue
    owner=$(docker_local container inspect --format "{{index .Config.Labels \"$owner_label\"}}" "$resource")
    [[ $owner == "$fixture_owner" ]] || die "Refusing foreign container: $resource"
  done <<<"$containers"
  volumes=$(docker_local volume ls --format '{{.Name}}')
  for resource in db-data redis-data server-local-data; do
    if grep -Fqx "${project}_$resource" <<<"$volumes"; then
      assert_owner volume "${project}_$resource"
    fi
  done
  networks=$(docker_local network ls --format '{{.Name}}')
  if grep -Fqx "${project}_default" <<<"$networks"; then
    assert_owner network "${project}_default"
  fi
}

http() {
  curl --noproxy '*' --resolve "$host:$port:127.0.0.1" \
    --fail --silent --show-error --max-time 10 "$url$1"
}

db_query() {
  compose exec -T server sh -ec \
    'exec psql -X -qAt -v ON_ERROR_STOP=1 "$PG_DATABASE_URL" -c "$1"' sh "$1"
}

fixture_ready() {
  local schema
  schema=$(db_query "SELECT \"databaseSchema\" FROM core.workspace WHERE id = '$workspace_id' AND \"activationStatus\" = 'ACTIVE' AND \"deletedAt\" IS NULL") || return 1
  [[ $schema =~ ^workspace_[a-z0-9]+$ ]] || return 1
  [[ $(db_query "SELECT count(*) FROM \"$schema\".company") =~ ^[1-9][0-9]*$ ]] || return 1
  [[ $(db_query "SELECT count(*) FROM core.\"user\" WHERE email = '$account'") == 1 ]]
}

verify_ready() {
  local server_id worker_id image_id container
  local bindings
  if [[ $lane == ci ]]; then
    bindings=$(docker_local container inspect --format '{{range (index .HostConfig.PortBindings "3000/tcp")}}{{println .HostIp .HostPort}}{{end}}' "$(compose ps -q server)")
    grep -Fqx "127.0.0.1 $port" <<<"$bindings" &&
      grep -Fqx "::1 $port" <<<"$bindings" || die 'Expected both loopback bindings.'
  else
    bindings=$(compose port server 3000)
    [[ $bindings == "127.0.0.1:$port" ]] || die 'Expected a loopback-only HTTP port.'
  fi
  http /healthz | grep -Eq '"status"[[:space:]]*:[[:space:]]*"ok"' ||
    die 'Twenty health response was not ready.'
  http / | grep -i '<html' >/dev/null || die 'Twenty did not serve the frontend document.'
  http /client-config | compose exec -T server jq -e --arg url "$url" --arg version "$app_version" \
    '.serverUrl == $url and .appVersion == $version and .signInPrefilled and (.isMultiWorkspaceEnabled == false)' >/dev/null ||
    die 'Twenty client configuration does not match the fixture.'
  [[ $(compose exec -T redis redis-cli ping) == PONG ]] || die 'Redis did not respond.'
  fixture_ready || die 'The seeded workspace and Companies fixture are incomplete.'
  image_id=$(docker_local image inspect --format '{{.Id}}' "$image")
  server_id=$(compose ps -q server)
  worker_id=$(compose ps -q worker)
  for container in "$server_id" "$worker_id"; do
    [[ $(docker_local container inspect --format '{{.Image}} {{.State.Running}}' "$container") == "$image_id true" ]] ||
      die 'Expected a running server and worker from the pinned source image.'
  done
  printf 'HTTP, PostgreSQL fixture, Redis and running worker verified for %s at %s\n' "$revision" "$url"
}

wait_for() {
  if ! compose up -d --wait --wait-timeout 240 "$@"; then
    compose ps >&2
    die 'Compose readiness failed. Inspect the lane with logs before retrying.'
  fi
}

install_fixture() {
  local workspace_count
  wait_for server
  [[ $(db_query "SELECT to_regclass('core.workspace') IS NOT NULL") == t ]] ||
    die 'Twenty started without a usable database schema. Inspect logs or explicitly reset this lane.'
  if ! fixture_ready; then
    workspace_count=$(db_query 'SELECT count(*) FROM core.workspace') ||
      die 'Could not inspect the fixture workspace table.'
    [[ $workspace_count == 0 ]] ||
      die 'The fixture is incomplete and the database is populated. Inspect logs or explicitly reset this lane.'
    compose exec -T server yarn command:prod workspace:seed:dev --light
    fixture_ready || die 'The native seed command did not produce a complete Companies fixture.'
  fi
  wait_for worker
  verify_ready
}

check_resources
case "$action" in
  install)
    ensure_image
    install_fixture
    if [[ $lane == ci ]]; then touch "$state/complete"; fi
    ;;
  status)
    compose ps
    verify_ready
    ;;
  logs) compose logs --no-color --tail 120 ;;
  restart)
    ensure_image
    compose restart server worker
    wait_for worker
    verify_ready
    ;;
  stop) compose stop ;;
  destroy)
    compose down --volumes
    rm -f -- "$env_file" "$state/complete"
    ;;
  reset)
    ensure_image
    compose down --volumes
    install_fixture
    ;;
esac
