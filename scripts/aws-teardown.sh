#!/bin/sh
# Remove the public server created by scripts/aws-launch.sh. Run in AWS CloudShell.
# The machine and its disk are deleted for good, including the database on it.
# Usage: sh drop/scripts/aws-teardown.sh
set -e
ids=$(aws ec2 describe-instances \
    --filters Name=tag:Name,Values=drop Name=instance-state-name,Values=pending,running,stopping,stopped \
    --query 'Reservations[].Instances[].InstanceId' --output text)
if [ -z "$ids" ]; then
    echo "no drop server found"
    exit 0
fi
# shellcheck disable=SC2086
aws ec2 terminate-instances --instance-ids $ids >/dev/null
# shellcheck disable=SC2086
aws ec2 wait instance-terminated --instance-ids $ids
echo "terminated: $ids"
