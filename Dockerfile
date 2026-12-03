# 镜像里只有 Linux 可执行文件、编译后的 Python 扩展、合并 venv，
# 以及打包时复制进来的系统动态库（docker/image/libs）。
# Trueno 目录与 /opt/python 由 docker_run.sh 外挂，不计入镜像体积。
# sources 与缓存目录同样外挂。构建机访问不到 Debian 软件源，所以这里不 apt-get。
FROM debian:bookworm-slim

WORKDIR /opt/algorithmweb
COPY docker/image/ /opt/algorithmweb/
RUN chmod +x /opt/algorithmweb/algorithm_web \
    && mkdir -p /opt/algorithmweb/sources \
        /opt/algorithmweb/model/trueno3_src-master-0.0.10

ENV LD_LIBRARY_PATH=/opt/algorithmweb/libs
ENV PATH="/opt/algorithmweb/venv/bin:${PATH}"
ENV RUST_PORTAL_PROJECT_ROOT=/opt/algorithmweb
ENV OPEN_BROWSER=0
ENV PORT=3000
EXPOSE 3000
CMD ["./algorithm_web"]
