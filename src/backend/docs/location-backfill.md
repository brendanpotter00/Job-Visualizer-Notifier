# Changing a location that is already stored

A new rule or prompt changes only texts the app has never seen. A text it has seen keeps
its stored answer (`location_aliases` and `alias_locations`), and its jobs keep their rows
in `job_locations`. To change those too, move them in a data migration.

This one makes "New York City, NY, US" the same place as "New York, NY, US". Names find the
rows, because ids differ between databases:

```python
def upgrade() -> None:
    places = "locations old, locations new"
    pair = (
        "old.canonical_name = 'New York City, NY, US' AND old.kind = 'city'"
        " AND new.canonical_name = 'New York, NY, US' AND new.kind = 'city'"
    )
    # A job or a text can have both places already, so insert what is missing and delete,
    # instead of an UPDATE that would break the primary key.
    op.execute(f"""
        INSERT INTO job_locations (job_listing_id, normalized_location_id, is_primary)
        SELECT j.job_listing_id, new.id, j.is_primary
          FROM job_locations j, {places} WHERE j.normalized_location_id = old.id AND {pair}
        ON CONFLICT (job_listing_id, normalized_location_id)
        DO UPDATE SET is_primary = job_locations.is_primary OR excluded.is_primary
    """)
    op.execute(f"""
        INSERT INTO alias_locations (raw_text, normalized_location_id, position)
        SELECT a.raw_text, new.id, a.position
          FROM alias_locations a, {places} WHERE a.normalized_location_id = old.id AND {pair}
        ON CONFLICT (raw_text, normalized_location_id)
        DO UPDATE SET position = least(alias_locations.position, excluded.position)
    """)
    for table in ("job_locations", "alias_locations"):
        op.execute(
            f"DELETE FROM {table} t USING {places}"
            f" WHERE t.normalized_location_id = old.id AND {pair}"
        )
    op.execute(f"DELETE FROM locations old USING locations new WHERE {pair}")


def downgrade() -> None:
    """Nothing: which jobs had the old place is not kept."""
```

- **Another country:** `job_listings.primary_country` is a copy. Call
  `recompute_primary_country_for` (`scripts/shared/database.py`) for the jobs you moved.
- **Saved filters** keep the place by name, in `user_saved_filters`. Move that name too if
  somebody can have picked it.
- **Try it:** `./local reset` runs the migration over about 5,000 real jobs. The sample has
  far fewer texts than production, so count the rows it will touch before you ship.
