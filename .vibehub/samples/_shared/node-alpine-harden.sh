#!/bin/sh
set -eu
apk upgrade --no-cache
rm -rf /usr/local/lib/node_modules/npm /usr/local/bin/npm /usr/local/bin/npx
