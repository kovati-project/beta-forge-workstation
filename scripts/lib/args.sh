#!/usr/bin/env bash
# Shared helpers: answer -h/--help and refuse unknown arguments before a script
# does anything. The script defines usage() and then sources this file, right
# after `set`; scripts/tests/test-script-help.sh checks that order.
#
# help_arg "$@"        -h or --help as the first argument: usage, exit 0
# no_args "$@"         for a script that takes no argument: help_arg, and every
#                      other argument is refused
# usage_error MESSAGE  the message and the usage on stderr, exit 2

help_arg() {
    case "${1-}" in
        -h|--help) usage; exit 0 ;;
    esac
}

usage_error() {
    printf 'ERROR: %s\n' "$*" >&2
    usage >&2
    exit 2
}

no_args() {
    help_arg "$@"
    [ $# -eq 0 ] || usage_error "unknown argument: $1"
}
