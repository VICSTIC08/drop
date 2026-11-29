#!/bin/sh
# Create the public server on AWS. Run this in AWS CloudShell (the terminal icon
# in the AWS console), which is already signed in to the account:
#
#   git clone https://github.com/VICSTIC08/drop.git
#   sh drop/scripts/aws-launch.sh you@example.com
#
# It creates a firewall (security group), starts one Ubuntu machine that installs
# and starts the whole system by itself (scripts/server.sh), sets a budget alert
# for the email given, and waits until the site answers over HTTPS.
# To remove everything again: sh drop/scripts/aws-teardown.sh
set -e
cd "$(dirname "$0")/.."

email=${1:-}
region=${AWS_REGION:-$(aws configure get region)}
repo=$(git config --get remote.origin.url)
size=${INSTANCE_TYPE:-t3.small}

existing=$(aws ec2 describe-instances \
    --filters Name=tag:Name,Values=drop Name=instance-state-name,Values=pending,running,stopping,stopped \
    --query 'Reservations[].Instances[].InstanceId' --output text)
if [ -n "$existing" ]; then
    echo "stop: a drop server already exists ($existing). Run scripts/aws-teardown.sh first."
    exit 1
fi

echo "region: $region"

# The newest Ubuntu 24.04 image, looked up from the list Canonical publishes on AWS.
image=$(aws ssm get-parameter \
    --name /aws/service/canonical/ubuntu/server/24.04/stable/current/amd64/hvm/ebs-gp3/ami-id \
    --query Parameter.Value --output text)
vpc=$(aws ec2 describe-vpcs --filters Name=is-default,Values=true --query 'Vpcs[0].VpcId' --output text)

# Security group = the machine's firewall. Open: 80 and 443 to everyone (web).
# Port 22 (SSH) only to AWS's own "EC2 Instance Connect" service, so a terminal
# can be opened from the AWS console but not from the open internet.
group=$(aws ec2 describe-security-groups \
    --filters Name=group-name,Values=drop-web Name=vpc-id,Values="$vpc" \
    --query 'SecurityGroups[0].GroupId' --output text)
if [ -z "$group" ] || [ "$group" = "None" ]; then
    group=$(aws ec2 create-security-group --group-name drop-web \
        --description "drop: web traffic" --vpc-id "$vpc" --query GroupId --output text)
    aws ec2 authorize-security-group-ingress --group-id "$group" --protocol tcp --port 80 --cidr 0.0.0.0/0 >/dev/null
    aws ec2 authorize-security-group-ingress --group-id "$group" --protocol tcp --port 443 --cidr 0.0.0.0/0 >/dev/null
    connect=$(aws ec2 describe-managed-prefix-lists \
        --filters "Name=prefix-list-name,Values=com.amazonaws.$region.ec2-instance-connect" \
        --query 'PrefixLists[0].PrefixListId' --output text 2>/dev/null || true)
    if [ -n "$connect" ] && [ "$connect" != "None" ]; then
        aws ec2 authorize-security-group-ingress --group-id "$group" \
            --ip-permissions "IpProtocol=tcp,FromPort=22,ToPort=22,PrefixListIds=[{PrefixListId=$connect}]" >/dev/null \
            || echo "note: could not open SSH for EC2 Instance Connect; the site does not need it"
    fi
    echo "created security group $group"
fi

# The admin token guards creating drops. Made here so it can be shown at the end.
token=$(openssl rand -hex 24)

# "User data" is a script the new machine runs once, as root, on its first start.
boot=$(mktemp)
cat > "$boot" <<BOOT
#!/bin/sh
export HOME=/root
apt-get update -qq
apt-get install -y -qq git
git clone $repo /opt/drop
cd /opt/drop
ADMIN_TOKEN=$token sh scripts/server.sh
BOOT

id=$(aws ec2 run-instances \
    --image-id "$image" --instance-type "$size" \
    --security-group-ids "$group" \
    --user-data "file://$boot" \
    --block-device-mappings 'DeviceName=/dev/sda1,Ebs={VolumeSize=16,VolumeType=gp3}' \
    --metadata-options HttpTokens=required \
    --tag-specifications 'ResourceType=instance,Tags=[{Key=Name,Value=drop}]' \
    --query 'Instances[0].InstanceId' --output text)
rm -f "$boot"
echo "started $id ($size), waiting for it to boot..."
aws ec2 wait instance-running --instance-ids "$id"
ip=$(aws ec2 describe-instances --instance-ids "$id" \
    --query 'Reservations[0].Instances[0].PublicIpAddress' --output text)
host=$(echo "$ip" | tr . -).sslip.io

if [ -n "$email" ]; then
    account=$(aws sts get-caller-identity --query Account --output text)
    aws budgets create-budget --account-id "$account" \
        --budget '{"BudgetName":"drop-monthly","BudgetLimit":{"Amount":"10","Unit":"USD"},"TimeUnit":"MONTHLY","BudgetType":"COST"}' \
        --notifications-with-subscribers "[{\"Notification\":{\"NotificationType\":\"ACTUAL\",\"ComparisonOperator\":\"GREATER_THAN\",\"Threshold\":80},\"Subscribers\":[{\"SubscriptionType\":\"EMAIL\",\"Address\":\"$email\"}]}]" \
        >/dev/null 2>&1 \
        && echo "budget alert set: email to $email at 80% of US\$10 a month" \
        || echo "note: budget alert NOT set (it may already exist); set it in the Billing console"
fi

echo "the machine is installing Docker and building the app: about 5 minutes."
echo "waiting for https://$host ..."
tries=0
until curl -fsS "https://$host/healthz" >/dev/null 2>&1; do
    tries=$((tries + 1))
    if [ "$tries" -gt 90 ]; then
        echo "stop: the site did not answer in 15 minutes. What the machine printed:"
        aws ec2 get-console-output --instance-id "$id" --latest --output text | tail -60
        exit 1
    fi
    sleep 10
done

echo
echo "done: the site is live at https://$host"
echo "on your own machine, in the repo, run the smoke test:"
echo "  ADMIN_TOKEN=$token uv run python scripts/smoke.py https://$host"
