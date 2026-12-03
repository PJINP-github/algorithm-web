#!/bin/bash

set -exuo

tag=torch2.1.0-cu118-base2

docker build -t trueno3:$tag .

docker save trueno3:$tag > t3_$tag.tar.gz
