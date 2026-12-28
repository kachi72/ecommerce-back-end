# Catalogue architecture

Categories form a hierarchy using a nullable parent ID and ordered sibling positions. Repository queries walk the tree. Moving a category moves its descendants with it. A product has one primary category and can have additional category assignments. An inactive ancestor of the primary category hides the product from public reads.

Collections are editorial selections. A collection has its own publication window, an optional homepage position, and ordered product memberships. Each membership can have a narrower visibility window. A product can appear in multiple collections. Removing a membership preserves the product.

Products own merchandising copy, canonical and historical slugs, normalized tags, option definitions and ordered option values. Variants represent selectable combinations. Within one product, each combination is unique. Globally, each normalized SKU is unique. Downstream order lines reference the variant UUID. SKU changes consult the order-reference port. The pre-orders adapter currently reports no references.

Publication requires product copy, a reachable active primary category and a complete active variant. The public query also checks lifecycle, archival and the publication window at request time. The start is inclusive and the end is exclusive. An old slug redirects only while its destination is visible. Archival removes both addresses from public discovery.

Catalogue permissions come from the active local account and session. Use cases commit versioned mutations, named audit events and PostgreSQL cache generations together. Read-only browsing and preview do not write audit events. Redis holds bounded public projections. Preview reads use the private repository.

Pricing, inventory, reviews and analytics have separate owners. Storefronts can already persist product and variant UUIDs. Quantities, monetary values and star ratings become meaningful when their respective domains supply them.

See [Storefront and administrator screens](customer-catalogue.md), [Editorial collections](editorial-collections.md) and the [media decision](adr/0002-catalogue-media-deferred.md).
