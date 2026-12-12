output "bucket_name" {
  value       = aws_s3_bucket.web.id
  description = "Bucket where the compiled Flutter web app is uploaded"
}

output "distribution_id" {
  value       = aws_cloudfront_distribution.web.id
  description = "CloudFront distribution ID (cache invalidation after each deploy)"
}

output "website_url" {
  value       = "https://${var.domain_name}"
  description = "Public URL of the web page"
}

output "distribution_domain_name" {
  value       = aws_cloudfront_distribution.web.domain_name
  description = "CloudFront domain name of the distribution; the alias records published as DNS contract records point to it"
}
