# Customer catalogue

All routes use anonymous GET under `/api/v1/catalogue`.

| Path | Successful response |
| --- | --- |
| `/categories` | Ordered roots. Each node has `slug`, `name`, root-to-self `breadcrumbs`, and `children`. |
| `/collections` | Published collection summaries. Use `?homepage=true` for featured slots in homepage order. |
| `/collections/{slug}` | Editorial copy and ordered `product_ids` within the current membership window. |
| `/products` | `items`, `page`, `page_size` and `total`. Page numbers start at 1. The default page size is 24, the maximum is 100. |
| `/products/{slug}` | Public product copy, options with selectable values, and active variants. Follow the `Location` header on a 308 and update the canonical URL. |

For example, `/api/v1/catalogue/products?category=dresses&colour=navy&size=m&size=l&sort=newest` returns a dress only if one active variant is navy and has size M or L. Category slugs include their visible descendants. Repeat `category`, `collection`, `season`, or `tag` to match any supplied value within that filter. Repeat `option_value` with durable value UUIDs to require all those values on one variant. `colour`, `size` and `length` match normalized labels. The `label` filter accepts `new`, `limited` and `exclusive`; all requested flags must match.

`q` searches words in product names and copy, assigned tags, visible category names and eligible collection titles using PostgreSQL’s simple dictionary. `newest` orders by effective publication time. `editorial` uses featured collection slots and membership positions, or the selected collection’s membership order. Product UUID breaks ties. `created_from`, `created_before`, `published_from` and `published_before` take timestamps with an offset. Starts are inclusive and ends exclusive. Invalid or unsupported filters return 422. An empty page is a successful response. Hidden and unknown detail slugs both return 404.

Product cards contain `media: []` and explicit `available: false` projections for `price`, `availability` and `rating`. The inventory projection describes missing inventory data. It does not mark a garment as sold out. SKU and admin version fields are absent from storefront variants. Use the variant ID for a selection.

Successful responses supply `Vary: Accept-Encoding`. The ordinary cache policy is `public, max-age=60, stale-while-revalidate=120`. Freshness and stale reuse are shortened at scheduled visibility boundaries. A manual edit can remain in an already-fresh browser or intermediary cache during its advertised lifetime.


## Administrator catalogue screens

Use the session cookie for every request under `/api/v1/admin/catalogue`. Send the configured trusted Origin with edits. Use the private category, collection and product lists to find resources by ID or canonical slug. The product list also accepts an exact SKU. Lists return `items`, `page`, `page_size` and `total`.

Open an editor with `GET /products/{product_id}`, `GET /collections/{collection_id}` or `GET /categories/{category_id}` under the admin prefix. Send the observed `expected_version` with edits, including nested option and membership changes. Variant edits also carry `variant_version`. Reorder requests contain the complete sibling set. On 409, reload the editor before submitting another edit. On a successful nested mutation, reload its parent to obtain the current aggregate version.

Use `GET /products/{product_id}/preview` for drafts and scheduled products. The response contains a storefront-shaped `product` and separate status, version and schedule fields. Keep previews out of client-side public caches. Publication returns the accepted version. On 422, display the unmet requirements in `error.details.missing`. Reauthenticate when a sensitive action returns the session freshness error.

To create a draft from an existing product, post a new name, slug and observed source version to `/products/{product_id}/duplicate`. The four optional booleans select categories, tags, merchandising copy and option definitions. Set new SKUs when creating the new product's variants. A draft created without copy or categories needs those fields before publication.
