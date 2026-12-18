#!/usr/bin/env bash
set -eo pipefail
cd "$(dirname "$0")/../.."
source scripts/env.sh
export ROS_AUTOMATIC_DISCOVERY_RANGE=LOCALHOST ROS_DOMAIN_ID=86
mkdir -p runs/interrupt-lab
exec flock -n -E 75 runs/interrupt-lab/demo.lock /usr/bin/python3 -u demos/interrupt-lab/experiment.py "$@"
