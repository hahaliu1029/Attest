FROM python:3.12-slim-bookworm

ARG DEBIAN_MIRROR=https://deb.debian.org
RUN sed -i "s|http://deb.debian.org|${DEBIAN_MIRROR}|g" /etc/apt/sources.list.d/debian.sources

WORKDIR /opt/demo
COPY demo_app.py ./
COPY demo.conf /etc/attest/services.d/demo.conf
COPY healthcheck.sh /etc/attest/healthcheck.sh
COPY product.env /etc/attest/product.env
