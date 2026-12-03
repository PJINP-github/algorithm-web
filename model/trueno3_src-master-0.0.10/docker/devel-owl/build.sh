#!/bin/bash

docker  build -f Dockerfile-engine -t owl_vit:torch2.1.0-cuda11.8-cudnn8-devel-tensorrt8.6.1.6 .

