#!/usr/bin/env bash
# One temporary GPU server for experiments (LoRA tests, training, benchmarks). Not for the service: see lab.sh.
#
#   deploy/devbox.sh check        test credentials and permissions, creates nothing
#   deploy/devbox.sh up           start it: spot first, on-demand if there is no spot
#   deploy/devbox.sh wait         until SSH, the GPU and Docker answer
#   deploy/devbox.sh ssh [cmd]    open a shell, or run one command
#   deploy/devbox.sh tunnel       its port 8002 on localhost:8002 (long-running)
#   deploy/devbox.sh extend [h]   shut down h hours from now instead (default 1)
#   deploy/devbox.sh status       what exists and when it stops; exit code 1 if something is still there
#   deploy/devbox.sh down         delete the server, its disk, firewall rule and key
#
# It shuts down and deletes itself after DEVBOX_HOURS (default 3). The reaper is the second safety net,
# only in the region of the bootstrap stack.
#
# Env: AWS_PROFILE, DEVBOX_REGION (default eu-north-1), DEVBOX_HOURS, DEVBOX_MARKET (auto | spot | on-demand),
#      DEVBOX_TYPES (default "g6.xlarge"; tried in order), DEVBOX_DISK_GB (default 150)
set -euo pipefail

export AWS_REGION="${DEVBOX_REGION:-eu-north-1}" AWS_PAGER=""
PROJECT="${TF_VAR_name:-jaguarserve}"
NAME="$PROJECT-devbox"
HOURS="${DEVBOX_HOURS:-3}"
MARKET="${DEVBOX_MARKET:-auto}"
read -ra TYPES <<<"${DEVBOX_TYPES:-g6.xlarge}"
DISK_GB="${DEVBOX_DISK_GB:-150}"
AMI_PARAM=/aws/service/deeplearning/ami/x86_64/base-oss-nvidia-driver-gpu-ubuntu-24.04/latest/ami-id
# Not in the repo folder: SSH refuses keys on a Windows drive, where every file is readable by all.
KEY_DIR="${XDG_STATE_HOME:-$HOME/.local/state}/$NAME"
KEY="$KEY_DIR/id_ed25519"
LIVE="Name=instance-state-name,Values=pending,running,stopping,stopped"
MINE="Name=tag:Name,Values=$NAME"

log() { printf '\033[1m==> %s\033[0m\n' "$*"; }
die() { echo "error: $*" >&2; exit 1; }
whole_hours() { [[ "$1" =~ ^([1-9]|1[0-9]|2[0-4])$ ]] || die "hours must be a whole number from 1 to 24, got '$1'"; }
expiry() { date -u -d "+$1 hours" +%Y-%m-%dT%H:%M:%SZ; }
# AWS prints "None" for an empty result.
q() { aws ec2 "$@" --output text | sed '/^None$/d'; }

server() { q describe-instances --filters "$MINE" "$LIVE" --query "Reservations[].Instances[].$1"; }
group_id() { q describe-security-groups --filters "Name=group-name,Values=$NAME" --query 'SecurityGroups[].GroupId'; }

launch() { # type, market, subnet, extra arguments; prints the instance id
  local type="$1" market="$2" subnet="$3" ami tags
  shift 3
  local args=()
  ami="$(aws ssm get-parameter --name "$AMI_PARAM" --query Parameter.Value --output text)"
  tags="Tags=[{Key=Name,Value=$NAME},{Key=project,Value=$PROJECT},{Key=role,Value=devbox},{Key=lab-expires-at,Value=$(expiry "$HOURS")}]"
  [[ "$market" == spot ]] && args+=(--instance-market-options '{"MarketType":"spot","SpotOptions":{"SpotInstanceType":"one-time"}}')
  [[ -n "$subnet" ]] && args+=(--subnet-id "$subnet")
  # The first thing it does is schedule its own end. "terminate" turns that shutdown into a delete.
  aws ec2 run-instances --image-id "$ami" --instance-type "$type" --count 1 \
    --instance-initiated-shutdown-behavior terminate \
    --user-data "$(printf '#!/bin/bash\nshutdown -P +%d\n' $((HOURS * 60)))" \
    --metadata-options HttpTokens=required,HttpPutResponseHopLimit=2 \
    --block-device-mappings "DeviceName=/dev/sda1,Ebs={VolumeSize=$DISK_GB,VolumeType=gp3,Encrypted=true,DeleteOnTermination=true}" \
    --tag-specifications "ResourceType=instance,$tags" "ResourceType=volume,$tags" \
    "${args[@]}" "$@" --query 'Instances[0].InstanceId' --output text
}

cmd_check() {
  whole_hours "$HOURS"
  aws sts get-caller-identity --query Account --output text >/dev/null || die "no AWS access: set AWS_PROFILE"
  local err
  for market in spot on-demand; do
    err="$(launch "${TYPES[0]}" "$market" "" --dry-run 2>&1 >/dev/null || true)"
    [[ "$err" == *DryRunOperation* ]] && echo "  ok ${TYPES[0]} $market" || echo "  ! ${TYPES[0]} $market: $err"
  done
  if profile_exists; then echo "  ok access to the models bucket"
  else echo "  - no access to the models bucket (optional; needs: deploy/lab.sh bootstrap)"; fi
}

profile_exists() { aws iam get-instance-profile --instance-profile-name "$NAME" >/dev/null 2>&1; }

# Only this computer may reach SSH. Called again before each connection, in case your IP changed.
allow_me() {
  local ip err
  ip="$(curl -fsS https://checkip.amazonaws.com | tr -d '[:space:]')"
  err="$(aws ec2 authorize-security-group-ingress --group-id "$1" --protocol tcp --port 22 --cidr "$ip/32" 2>&1 >/dev/null)" ||
    [[ "$err" == *InvalidPermission.Duplicate* ]] || die "$err"
}

cmd_up() {
  whole_hours "$HOURS"
  [[ "$MARKET" =~ ^(auto|spot|on-demand)$ ]] || die "DEVBOX_MARKET must be auto, spot or on-demand"
  [[ -z "$(server InstanceId)" ]] || die "a devbox already exists: deploy/devbox.sh status"
  local vpc sg subnets markets=("$MARKET") id="" out args=()
  [[ "$MARKET" == auto ]] && markets=(spot on-demand)
  vpc="$(q describe-vpcs --filters Name=is-default,Values=true --query 'Vpcs[].VpcId')"
  [[ -n "$vpc" ]] || die "no default network in $AWS_REGION: aws ec2 create-default-vpc"
  subnets="$(q describe-subnets --filters Name=default-for-az,Values=true --query 'Subnets[].SubnetId')"

  trap 'log "failed: cleaning up"; cmd_down' EXIT
  mkdir -p "$KEY_DIR" && chmod 700 "$KEY_DIR" && rm -f "$KEY" "$KEY.pub" "$KEY_DIR/known_hosts"
  ssh-keygen -q -t ed25519 -N '' -C "$NAME" -f "$KEY"
  aws ec2 delete-key-pair --key-name "$NAME" >/dev/null
  aws ec2 import-key-pair --key-name "$NAME" --public-key-material "fileb://$KEY.pub" >/dev/null
  sg="$(group_id)"
  [[ -n "$sg" ]] || sg="$(aws ec2 create-security-group --group-name "$NAME" --description "devbox SSH" --vpc-id "$vpc" \
    --tag-specifications "ResourceType=security-group,Tags=[{Key=project,Value=$PROJECT}]" --query GroupId --output text)"
  allow_me "$sg"
  args=(--key-name "$NAME" --security-group-ids "$sg")
  profile_exists && args+=(--iam-instance-profile "Name=$NAME")

  for market in "${markets[@]}"; do for type in "${TYPES[@]}"; do for subnet in $subnets; do
    if out="$(launch "$type" "$market" "$subnet" "${args[@]}" 2>&1)"; then id="$out"; break 3; fi
    case "$out" in
      *InsufficientInstanceCapacity* | *Unsupported* | *SpotMaxPriceTooLow* | *MaxSpotInstanceCountExceeded* | *VcpuLimitExceeded*)
        echo "  no $market $type in $subnet: $(sed -n 's/.*(\([A-Za-z]*\)).*/\1/p' <<<"$out" | head -1)" ;;
      *) echo "$out" >&2; exit 1 ;;
    esac
  done; done; done
  [[ -n "$id" ]] || { echo "no GPU server available in $AWS_REGION now: try later, or another DEVBOX_REGION" >&2; exit 1; }
  trap - EXIT
  log "$id ($market $type) is starting. It deletes itself in $HOURS h. Next: deploy/devbox.sh wait"
}

remote() {
  local ip
  ip="$(server PublicIpAddress)"
  [[ -n "$ip" ]] || die "no running devbox: deploy/devbox.sh up"
  ssh -i "$KEY" -o IdentitiesOnly=yes -o StrictHostKeyChecking=accept-new -o UserKnownHostsFile="$KEY_DIR/known_hosts" \
    -o ConnectTimeout=5 -o ServerAliveInterval=30 "${SSH_ARGS[@]}" "ubuntu@$ip" "$@"
}
SSH_ARGS=()

cmd_wait() {
  allow_me "$(group_id)"
  log "waiting for SSH, the GPU, Docker and the scheduled shutdown (a few minutes)"
  for _ in $(seq 60); do
    # shellcheck disable=SC2016  # expanded on the server
    if (remote 'test -e /run/systemd/shutdown/scheduled && nvidia-smi -L && sudo docker info --format "Docker {{.ServerVersion}}, runtimes: {{range \$k, \$v := .Runtimes}}{{\$k}} {{end}}"') 2>/dev/null; then
      log "ready"
      return
    fi
    sleep 5
  done
  die "not ready after 5 minutes: deploy/devbox.sh ssh, or deploy/devbox.sh down"
}

cmd_extend() {
  local id
  whole_hours "$1"
  id="$(server InstanceId)"
  [[ -n "$id" ]] || die "no devbox"
  allow_me "$(group_id)"
  aws ec2 create-tags --resources "$id" --tags "Key=lab-expires-at,Value=$(expiry "$1")"
  remote "sudo shutdown -P +$(($1 * 60))"  # replaces the earlier one
  log "it now deletes itself in $1 h"
}

cmd_status() {
  local found=0 out
  show() { if [[ -n "$2" ]]; then echo "  ! $1: $2"; found=1; else echo "  ok no $1"; fi; }
  log "devbox in $AWS_REGION"
  out="$(server "[InstanceId,InstanceType,InstanceLifecycle||'on-demand',State.Name,LaunchTime,Tags[?Key=='lab-expires-at']|[0].Value]")"
  show "server (id, type, market, state, started, stops)" "$out"
  show "disk" "$(q describe-volumes --filters "$MINE" --query 'Volumes[].[VolumeId,Size,State]')"
  show "firewall rule (free)" "$(group_id)"
  show "key (free)" "$(q describe-key-pairs --filters "Name=key-name,Values=$NAME" --query 'KeyPairs[].KeyName')"
  return $found
}

cmd_down() {
  trap - EXIT
  local ids sg
  ids="$(server InstanceId)"
  if [[ -n "$ids" ]]; then
    log "deleting $ids"
    # shellcheck disable=SC2086
    aws ec2 terminate-instances --instance-ids $ids >/dev/null
    # shellcheck disable=SC2086
    aws ec2 wait instance-terminated --instance-ids $ids
  fi
  sg="$(group_id)"
  [[ -z "$sg" ]] || aws ec2 delete-security-group --group-id "$sg" >/dev/null
  aws ec2 delete-key-pair --key-name "$NAME" >/dev/null
  rm -rf "$KEY_DIR"
  cmd_status
}

case "${1:-}" in
  check) cmd_check ;;
  up) cmd_up ;;
  wait) cmd_wait ;;
  ssh) shift; allow_me "$(group_id)"; remote "$@" ;;
  tunnel) allow_me "$(group_id)"; SSH_ARGS=(-N -L 127.0.0.1:8002:127.0.0.1:8002); log "localhost:8002 (Ctrl+C to stop)"; remote ;;
  extend) cmd_extend "${2:-1}" ;;
  status) cmd_status ;;
  down) cmd_down ;;
  *) sed -n '2,17p' "$0"; exit 1 ;;
esac
