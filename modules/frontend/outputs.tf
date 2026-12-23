output "bucket_name" {
  value       = module.bucket.bucket_name
  description = "Bucket where the compiled Flutter web app is uploaded"
}

output "distribution_id" {
  value       = module.distribution.distribution_id
  description = "CloudFront distribution ID (cache invalidation after each deploy)"
}

output "website_url" {
  value       = "https://${var.domain_name}"
  description = "Public URL of the web page"
}

output "distribution_domain_name" {
  value       = module.distribution.distribution_domain_name
  description = "CloudFront domain name of the distribution; the alias records published as DNS contract records point to it"
}
