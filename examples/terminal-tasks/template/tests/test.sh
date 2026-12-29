#!/bin/bash
# Adapted from SETA (github.com/camel-ai/seta), Apache License 2.0. pytest is in the image, so nothing is downloaded.
# pytest is content with a skipped test, for example when the solver broke what it needs. Here that is a failure.
report=/logs/verifier/junit.xml
mkdir -p /logs/verifier
rm -f "$report"
cd /
if timeout 540 python3 -I -m pytest /tests/test_outputs.py -rA -p no:cacheprovider --junitxml="$report" &&
  grep -q '<testsuite [^>]*skipped="0"' "$report"; then
  echo 1 > /logs/verifier/reward.txt
else
  echo 0 > /logs/verifier/reward.txt
fi
