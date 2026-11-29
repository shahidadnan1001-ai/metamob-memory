#!/usr/bin/env bash
# Create (or reuse) the AWS resources for MetaMob Memory. Safe to re-run.
#   deploy/provision-ec2.sh            uses your AWS CLI default region
# Resources (all tagged Project=metamob-memory):
#   key pair metamob-memory (private key: ~/.ssh/metamob-memory.pem)
#   security group metamob-memory: 22 from YOUR current IP only, 80 + 443 from anywhere
#   t4g.medium Ubuntu 24.04 arm64, 40 GB gp3, Docker installed by deploy/user-data.sh
#   Elastic IP associated with the instance
set -euo pipefail
cd "$(dirname "$0")/.."

NAME=metamob-memory
TYPE="${INSTANCE_TYPE:-t4g.medium}"
KEY_FILE="$HOME/.ssh/$NAME.pem"
REGION="$(aws configure get region || true)"; REGION="${AWS_REGION:-${REGION:?set a region: aws configure}}"
export AWS_REGION="$REGION"
TAGS="ResourceType=%s,Tags=[{Key=Project,Value=$NAME},{Key=Name,Value=$NAME}]"
echo "Region: $REGION   Instance type: $TYPE"

# Key pair
if ! aws ec2 describe-key-pairs --key-names "$NAME" >/dev/null 2>&1; then
  [ -f "$KEY_FILE" ] && { echo "$KEY_FILE exists but AWS has no key pair '$NAME'; move it away first."; exit 1; }
  aws ec2 create-key-pair --key-name "$NAME" --key-type ed25519 --query KeyMaterial --output text > "$KEY_FILE"
  chmod 400 "$KEY_FILE"; echo "Created key pair -> $KEY_FILE"
fi

# Security group (default VPC)
VPC=$(aws ec2 describe-vpcs --filters Name=is-default,Values=true --query 'Vpcs[0].VpcId' --output text)
SG=$(aws ec2 describe-security-groups --filters Name=group-name,Values="$NAME" Name=vpc-id,Values="$VPC" \
     --query 'SecurityGroups[0].GroupId' --output text)
if [ "$SG" = "None" ]; then
  SG=$(aws ec2 create-security-group --group-name "$NAME" --description "MetaMob Memory: SSH from admin IP, HTTP/HTTPS" \
       --vpc-id "$VPC" --tag-specifications "$(printf "$TAGS" security-group)" --query GroupId --output text)
  aws ec2 authorize-security-group-ingress --group-id "$SG" --protocol tcp --port 80 --cidr 0.0.0.0/0 >/dev/null
  aws ec2 authorize-security-group-ingress --group-id "$SG" --protocol tcp --port 443 --cidr 0.0.0.0/0 >/dev/null
  echo "Created security group $SG"
fi
MYIP=$(curl -fsS https://checkip.amazonaws.com | tr -d '[:space:]')
aws ec2 authorize-security-group-ingress --group-id "$SG" --protocol tcp --port 22 --cidr "$MYIP/32" >/dev/null 2>&1 \
  && echo "SSH allowed from $MYIP" || echo "SSH from $MYIP already allowed"

# Instance
IID=$(aws ec2 describe-instances --filters Name=tag:Project,Values="$NAME" \
      Name=instance-state-name,Values=pending,running,stopping,stopped \
      --query 'Reservations[0].Instances[0].InstanceId' --output text)
if [ "$IID" = "None" ]; then
  AMI=$(aws ssm get-parameter --name /aws/service/canonical/ubuntu/server/24.04/stable/current/arm64/hvm/ebs-gp3/ami-id \
        --query Parameter.Value --output text)
  IID=$(aws ec2 run-instances --image-id "$AMI" --instance-type "$TYPE" --key-name "$NAME" \
        --security-group-ids "$SG" --user-data file://deploy/user-data.sh \
        --block-device-mappings 'DeviceName=/dev/sda1,Ebs={VolumeSize=40,VolumeType=gp3,Encrypted=true}' \
        --metadata-options HttpTokens=required \
        --tag-specifications "$(printf "$TAGS" instance)" "$(printf "$TAGS" volume)" \
        --query 'Instances[0].InstanceId' --output text)
  echo "Launched $IID ($AMI)"
fi
aws ec2 start-instances --instance-ids "$IID" >/dev/null 2>&1 || true
aws ec2 wait instance-running --instance-ids "$IID"

# Elastic IP
ALLOC=$(aws ec2 describe-addresses --filters Name=tag:Project,Values="$NAME" --query 'Addresses[0].AllocationId' --output text)
if [ "$ALLOC" = "None" ]; then
  ALLOC=$(aws ec2 allocate-address --domain vpc --tag-specifications "$(printf "$TAGS" elastic-ip)" \
          --query AllocationId --output text)
fi
aws ec2 associate-address --instance-id "$IID" --allocation-id "$ALLOC" --allow-reassociation >/dev/null
IP=$(aws ec2 describe-addresses --allocation-ids "$ALLOC" --query 'Addresses[0].PublicIp' --output text)

echo
echo "Instance : $IID ($TYPE, $REGION)"
echo "Public IP: $IP (Elastic IP)"
echo "Site     : https://${IP//./-}.sslip.io"
echo "SSH      : ssh -i $KEY_FILE ubuntu@$IP"
echo "$IP" > deploy/.host
