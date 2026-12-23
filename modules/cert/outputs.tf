output "certificate_arn" {
  value       = module.certificate.certificate_arn
  description = "ARN of the issued CloudFront certificate (us-east-1); available only after the DNS validation completes, so a pending certificate never reaches the frontend unit"
}

output "pending_certificate_arn" {
  value       = module.certificate.pending_certificate_arn
  description = "ARN of the certificate as soon as it is created, possibly still pending validation. Only for the certificate workflow (aws acm describe-certificate to read the validation record). Never pass it to another unit: the frontend takes certificate_arn"
}

output "validation_record" {
  value       = module.certificate.validation_record
  description = "DNS validation record of the certificate (CNAME), published as a DNS contract record of kind validation"
}

output "alerts_topic_arn" {
  value       = module.alerts.topic_arn
  description = "ARN of the SNS topic that receives the certificate expiry alarms"
}
