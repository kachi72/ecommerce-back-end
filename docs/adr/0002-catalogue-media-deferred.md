# Defer catalogue media delivery (S3-005)

## Context

Product and variant identity are ready for downstream consumers before image ingestion and serving are available. MinIO is the selected storage system for images. Hosting, upload policy and public delivery still require implementation.

## Decision

Keep S3-005 open. Product cards and details expose an empty media array. Publication currently requires copy, a reachable active primary category and an active complete variant. Image readiness becomes enforceable when the media workflow ships. Provider-specific code belongs behind the storage port.

## Consequences and resumption

The frontend can handle empty media explicitly and omit image URLs. The non-media gate cannot establish visual release readiness. Resume when bucket access, object ownership, upload validation and storefront delivery are defined. Re-run S3-006 discovery, S3-008 cache invalidation and S3-009 journeys with actual assets, removal and image readiness transitions.
