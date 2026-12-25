# Editorial collections

S3-002 implements the collection domain and its read queries for the storefront and brand-owner screens. Customer HTTP routes are scheduled for S3-006 and admin routes for S3-007. The JSON examples show domain inputs for screen design and fixtures. Confirm route paths, request envelopes and response bodies against the shipped API before connecting the screens.

## Storefront

A collection is a flat editorial group such as *Summer Edit*. The same dress can appear in multiple collections and have a different position and schedule in each.

| Screen | Domain projection | Fields the screen can use |
| --- | --- | --- |
| Collection list or homepage card | `CollectionSummary` | `id`, `slug`, `title`, `short_description`, `homepage_position` |
| Collection detail | `CollectionView` | All summary fields, plus `description` and an ordered array of visible `product_ids` |

Render products in the returned order. The detail projection contains product IDs; S3-006 will define how the screen obtains product-card fields. Support an empty collection state because eligible products can expire or be withdrawn after the collection was published. Hero media is deferred to S3-005.

## Brand-owner screens

| Action | Domain input | Form behavior |
| --- | --- | --- |
| Create a draft | `CollectionCreate` | Send a title and slug, with optional short and long descriptions. Publishing is a separate action. |
| Edit copy | `CollectionUpdate` | Send `expected_version` and the edited fields. Omit untouched fields. Send `null` to clear an optional description. Title and slug cannot be cleared. |
| Schedule the collection or one membership | `CollectionSchedule` | Send the collection's `expected_version` and both intended time bounds. |
| Add a product | `CollectionMembershipInput` | Send the product ID, a free zero-based position, the collection version and optional membership dates. |
| Reorder the product lineup | `CollectionReorder` | Send the collection version and **all membership IDs** in the desired order, including members hidden from customers. |
| Feature or unfeature one collection | `HomepagePlacement` | Send the collection version and a free zero-based homepage position. Send `position: null` to release its slot. |
| Reorder homepage features | `FeaturedCollectionVersion` per entry | Submit every featured collection in its desired order, with each collection's ID and observed version. |

**Keep three IDs distinct.** The collection ID identifies the edit screen. The product ID identifies the garment selected in the product picker. The membership ID identifies that garment's placement in this specific collection. Capture the membership ID from admin data for removal, scheduling and dragging. The public `product_ids` list cannot supply it.

For example, adding a garment to the first position of *Summer Edit* uses the selected **product ID**:

```json
{
  "expected_version": 4,
  "product_id": "622679ed-b93e-4db8-95b9-3b73196aae18",
  "position": 0
}
```

Reordering a two-item collection uses **membership IDs**. Use the version from the latest admin state:

```json
{
  "expected_version": 7,
  "member_ids": [
    "59556f2c-b7d4-409a-9439-424f81b7d7dd",
    "7160e9ee-e93d-4de6-8638-bc196ce9eab1"
  ]
}
```

## Scheduling and publishing

`CollectionWindow` defines the common rules for collection and membership schedules. Send timestamps with an explicit offset, for example `2027-06-01T00:00:00Z`. Visibility starts at the start instant and ends at the end instant. A null bound leaves that side open.

**Saving a schedule replaces both bounds.** If an admin edits only the start date, send the existing end date as well. An omitted end becomes null and removes the previous cutoff. By contrast, saving editorial copy preserves omitted fields.

For a June campaign, set the collection window from June 1 to July 1. To introduce a dress on June 15, give its membership a June 15 start. Customers see the dress only while the collection, membership and product are all visible. Publishing requires at least one currently eligible product. A collection whose only member starts in the future needs to wait or include another eligible member. Archiving the collection releases its homepage slot and preserves its memberships.

## Conflicts and API handoff

Membership edits advance the **collection version**. Use the latest admin version after every successful mutation. On a stale-version conflict, preserve unsaved input, reload the collection or lineup, and let the admin review it before submitting again.

| Domain error | Status | Suggested UI response |
| --- | --- | --- |
| `catalogue_collection_version_conflict` | 409 | Reload the admin state and ask the user to review their edit. |
| `catalogue_collection_duplicate_member` | 409 | Show that the selected product is already in this collection. |
| `catalogue_collection_not_ready` | 409 | Explain that publishing requires a currently visible product. |
| `catalogue_collection_window` | 422 | Highlight the end date; it must follow the start. |
| `catalogue_collection_order` | 422 | For placement, check whether the slot is occupied. For a reorder, refresh the complete list. |

When S3-006 and S3-007 ship, complete this page with verified HTTP examples, pagination and product-card responses, the admin payload that supplies membership IDs and current versions, and a stale-write example from the running API. Admin access and session setup are covered in the [authentication guide](authentication.md).
