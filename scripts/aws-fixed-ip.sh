#!/bin/sh
# Give the server an address that does not change (an "Elastic IP"). Without it,
# the address, and so the site's hostname, changes whenever the machine is
# stopped and started. Run in AWS CloudShell after scripts/aws-launch.sh:
#
#   sh drop/scripts/aws-fixed-ip.sh
#
# Then, on the server, run scripts/server.sh again so it picks up the new name.
set -e

id=$(aws ec2 describe-instances \
    --filters Name=tag:Name,Values=drop Name=instance-state-name,Values=running \
    --query 'Reservations[0].Instances[0].InstanceId' --output text)
if [ -z "$id" ] || [ "$id" = "None" ]; then
    echo "stop: no running drop server. Run scripts/aws-launch.sh first."
    exit 1
fi

allocation=$(aws ec2 describe-addresses --filters Name=tag:Name,Values=drop \
    --query 'Addresses[0].AllocationId' --output text)
if [ -z "$allocation" ] || [ "$allocation" = "None" ]; then
    allocation=$(aws ec2 allocate-address --domain vpc \
        --tag-specifications 'ResourceType=elastic-ip,Tags=[{Key=Name,Value=drop}]' \
        --query AllocationId --output text)
    echo "reserved a fixed address ($allocation)"
fi
aws ec2 associate-address --instance-id "$id" --allocation-id "$allocation" >/dev/null
ip=$(aws ec2 describe-addresses --allocation-ids "$allocation" \
    --query 'Addresses[0].PublicIp' --output text)
host=$(echo "$ip" | tr . -).sslip.io

echo "done: the server's address is now $ip and will not change."
echo "the old hostname no longer works. The new one is https://$host"
echo "it starts answering after you run this on the server:"
echo "  cd /opt/drop && sudo git pull && sudo sh scripts/server.sh"
