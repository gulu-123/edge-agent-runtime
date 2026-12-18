#!/usr/bin/env bash
# Build the optional demo nodes outside the upstream checkout.
set -eo pipefail
cd "$(dirname "$0")/../.."
source scripts/env.sh
demo="$RUNTIME_ROOT/demos/interrupt-lab"
overlay="$RUNTIME_ROOT/cache/interrupt-lab"
ws="$RUNTIME_REPO/ros2_ws"
[[ -f "$ws/install/setup.bash" ]] || { echo 'Run bash scripts/build-test.sh first.' >&2; exit 2; }
expected=$(python3 -c 'import json; print(json.load(open("config/upstream.json"))["commit"])')
[[ "$(git -C "$RUNTIME_REPO" rev-parse HEAD)" == "$expected" ]] || {
  echo 'Unexpected upstream revision' >&2
  exit 2
}
mkdir -p "$overlay/src"
for pkg in device_bridge virtual_can_device task_executor; do
  cp -r "$ws/src/$pkg" "$overlay/src/"
done
cd "$overlay"
for pkg in device_bridge virtual_can_device; do
  cp "$demo/unix_transport.cpp" "src/$pkg/src/"
  sed -i "s|src/${pkg}_node.cpp)|src/${pkg}_node.cpp src/unix_transport.cpp)|" "src/$pkg/CMakeLists.txt"
  grep -Fq 'src/unix_transport.cpp' "src/$pkg/CMakeLists.txt"
done
patch --batch --fuzz=0 -p1 < "$demo/recheck.patch"
export CMAKE_BUILD_PARALLEL_LEVEL="${CMAKE_BUILD_PARALLEL_LEVEL:-2}"
export ROS_DOMAIN_ID=88 ROS_AUTOMATIC_DISCOVERY_RANGE=LOCALHOST
colcon build --parallel-workers 2 --cmake-args -DBUILD_TESTING=ON -DCMAKE_BUILD_TYPE=RelWithDebInfo
colcon test --packages-select task_executor --return-code-on-test-failure
colcon test-result --test-result-base build/task_executor
