# GPU server for experiments (deploy/devbox.sh): read and write the models bucket, nothing else.
# Free. The script works without it, but then the server cannot reach the bucket.

resource "aws_iam_role" "devbox" {
  name = "${var.name}-devbox"
  assume_role_policy = jsonencode({
    Version   = "2012-10-17"
    Statement = [{ Effect = "Allow", Principal = { Service = "ec2.amazonaws.com" }, Action = "sts:AssumeRole" }]
  })
}

resource "aws_iam_role_policy" "devbox" {
  name = "models-bucket"
  role = aws_iam_role.devbox.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      { Effect = "Allow", Action = ["s3:ListBucket"], Resource = aws_s3_bucket.models.arn },
      { Effect = "Allow", Action = ["s3:GetObject", "s3:PutObject"], Resource = "${aws_s3_bucket.models.arn}/*" },
    ]
  })
}

resource "aws_iam_instance_profile" "devbox" {
  name = "${var.name}-devbox"
  role = aws_iam_role.devbox.name
}
