# Catalogue API examples

The [screen contract](customer-catalogue.md) describes every public route, query parameter families, pagination and cache headers. The running application's `/openapi.json` lists the admin command paths and request schemas, including nested options, values, variants, homepage ordering and memberships.

## Browse

`GET /api/v1/catalogue/products?q=linen&colour=navy&size=m&page_size=1` returns HTTP 200. A matching page can look like this:

```json
{
  "items": [{
    "id": "a43b97f2-c57a-46f9-8555-a08bcb758153",
    "slug": "linen-coat",
    "name": "Linen coat",
    "short_description": "Unlined navy coat",
    "media": [],
    "price": {"available": false, "reason": "pricing_pending"},
    "availability": {"available": false, "reason": "inventory_pending"},
    "rating": {"available": false, "reason": "ratings_pending"}
  }],
  "page": 1, "page_size": 1, "total": 1
}
```

An empty result has `items: []` and `total: 0`. A historical detail URL returns HTTP 308 with the current relative detail path in `Location`. A hidden product and its aliases return HTTP 404 with `error.code` equal to `catalogue_product_not_found`.

## Admin commands

`POST /api/v1/admin/catalogue/categories` with a valid admin session, trusted Origin and the following JSON creates a root category:

```json
{"name":"Outerwear","slug":"outerwear","position":0}
```

The HTTP 201 response contains the resource ID, for example `{"id":"838af28b-180c-4556-af20-5d5bf30373da"}`. Load the category editor with that ID to obtain the version.

`POST /api/v1/admin/catalogue/products/{product_id}/publish` accepts `{"expected_version":4}`. HTTP 200 returns the ID, accepted version and an empty list of missing requirements. For HTTP 422 with `catalogue_product_not_ready`, render the items in `error.details.missing`. For HTTP 409 with `catalogue_product_version_conflict`, fetch the editor and reconcile the edit. An expired session requires signing in again. A sensitive action may require recent reauthentication.

Preview with `GET /api/v1/admin/catalogue/products/{product_id}/preview`. Keep that private response out of the storefront query cache, even when the product is already published.
