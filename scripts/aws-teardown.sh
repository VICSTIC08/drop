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
else
    # shellcheck disable=SC2086
    aws ec2 terminate-instances --instance-ids $ids >/dev/null
    # shellcheck disable=SC2086
    aws ec2 wait instance-terminated --instance-ids $ids
    echo "terminated: $ids"
fi

# A fixed address costs money while it is not attached to anything: give it back.
for allocation in $(aws ec2 describe-addresses --filters Name=tag:Name,Values=drop \
    --query 'Addresses[].AllocationId' --output text); do
    aws ec2 release-address --allocation-id "$allocation"
    echo "released fixed address $allocation"
done
