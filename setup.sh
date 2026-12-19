#!/usr/bin/env bash
# Convenience wrapper: ./setup.sh is the same as ./scripts/setup.sh
cd "$(dirname "$0")" && exec ./scripts/setup.sh "$@"