#!/bin/sh

cd "$(dirname "$0")"/.. || exit

xsd_path="packages/tool_util/src/galaxy/tool_util/xsd/galaxy.xsd"
# Lint the XSD, failing fast on a bad path or malformed schema
xmllint --noout "$xsd_path" || exit 1

test_tools_path='test/functional/tools'
# test all test tools except upload.xml which uses a non-standard conditional
# (without param) which does not survive xsd validation
set --
for tool_file in "$test_tools_path"/*.xml; do
    case "$tool_file" in
        *_conf.xml | */upload.xml) ;;
        *) set -- "$@" "$tool_file" ;;
    esac
done
# also test core tools, except those implemented by an internal <type class="..."/>
# which the XSD does not describe
for tool_file in packages/app/src/galaxy/tools/*.xml; do
    case "$tool_file" in
        *_macros.xml) ;;
        *) grep -q '<type class=' "$tool_file" || set -- "$@" "$tool_file" ;;
    esac
done
sh scripts/validate_tools.sh "$@"
