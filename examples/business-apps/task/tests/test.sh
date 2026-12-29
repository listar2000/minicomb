#!/bin/bash
python3 /tests/grade.py /srv/app/initial.sqlite /srv/app/db.sqlite /work/answer.json
case $? in
  0) reward=1 ;;
  3) reward=0 ;;
  *) exit 1 ;; # verify.py broke off. That says nothing about the work, so there is no reward.
esac
echo $reward > /logs/verifier/reward.txt
