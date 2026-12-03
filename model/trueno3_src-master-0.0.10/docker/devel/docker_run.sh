#!/bin/bash

set -exuo

docker run --gpus all -d \
  --network="host" \
  --privileged \
  -v /dev:/dev \
  -v /sys:/sys \
  -v /proc/cpuinfo:/proc/cpuinfo \
  -p 20011:20011 \
  -v build:/trueno \
  -v storage:/storage \
  trueno3:torch2.1.0-cu11.8-base \
  python3 main.py
