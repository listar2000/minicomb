#!/bin/sh
mkdir -p /logs/verifier
python3 -I /tests/grade.py /tests/expected.json /app/answer.json /logs/verifier/reward.json
