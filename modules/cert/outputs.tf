output "certificate_arn" {
  value       = aws_acm_certificate_validation.web.certificate_arn
  description = "ARN of the issued CloudFront certificate (us-east-1); available only after the DNS validation completes, so a pending certificate never reaches the frontend unit"
}

output "pending_certificate_arn" {
  value       = aws_acm_certificate.web.arn
  description = "ARN of the certificate as soon as it is created, possibly still pending validation. Only for the certificate workflow (aws acm describe-certificate to read the validation record). Never pass it to another unit: the frontend takes certificate_arn"
}

output "validation_record" {
  value = one([
    for option in aws_acm_certificate.web.domain_validation_options : {
      name  = option.resource_record_name
      type  = option.resource_record_type
      value = option.resource_record_value
    }
  ])
  description = "DNS validation record of the certificate (CNAME), published as a DNS contract record of kind validation"
}

output "alerts_topic_arn" {
  value       = aws_sns_topic.alerts.arn
  description = "ARN of the SNS topic that receives the certificate expiry alarms"
}
