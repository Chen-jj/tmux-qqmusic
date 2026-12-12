#!/usr/bin/env bash
# Shared launcher for the Python runtime selected at build time.
qqmusic_python() {
  local script=$1
  shift
  local interpreter
  IFS= read -r interpreter < "$ROOT/build/python-path"
  exec "$interpreter" "$ROOT/scripts/$script" "$@"
}
