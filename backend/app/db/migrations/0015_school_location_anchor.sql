-- Keep the first trusted coordinate independent of subsequent automatic updates.
ALTER TABLE schools ADD COLUMN location_anchor_lat double precision CHECK (location_anchor_lat BETWEEN 33 AND 39);
ALTER TABLE schools ADD COLUMN location_anchor_lng double precision CHECK (location_anchor_lng BETWEEN 124 AND 132);

-- The original coordinate history is unavailable on upgrade. Seed from the current
-- official location link only, leaving rows of uncertain provenance for review.
UPDATE schools SET location_anchor_lat = lat, location_anchor_lng = lng
WHERE source_id = 'DATA-05' AND location_source_id = 'DATA-05-LOC'
  AND lat IS NOT NULL AND lng IS NOT NULL;

ALTER TABLE schools ADD CONSTRAINT schools_location_anchor_complete CHECK (
    (location_anchor_lat IS NULL AND location_anchor_lng IS NULL)
    OR (location_anchor_lat IS NOT NULL AND location_anchor_lng IS NOT NULL AND lat IS NOT NULL AND lng IS NOT NULL)
);

ALTER TABLE schools DROP CONSTRAINT schools_location_review_check;
ALTER TABLE schools DROP CONSTRAINT schools_location_review_complete;
ALTER TABLE schools ADD CONSTRAINT schools_location_review_check
    CHECK (location_review IN ('COORDINATE_JUMP', 'COORDINATE_BASELINE_MISSING'));
ALTER TABLE schools ADD CONSTRAINT schools_location_review_complete CHECK (
    (location_review IS NULL AND location_review_lat IS NULL AND location_review_lng IS NULL AND location_review_record_id IS NULL
        AND location_review_shift_m IS NULL AND location_review_at IS NULL)
    OR (location_review IS NOT NULL AND location_review_lat IS NOT NULL AND location_review_lng IS NOT NULL
        AND location_review_record_id IS NOT NULL AND location_review_at IS NOT NULL AND lat IS NOT NULL
        AND ((location_review = 'COORDINATE_JUMP' AND location_review_shift_m IS NOT NULL)
          OR (location_review = 'COORDINATE_BASELINE_MISSING' AND location_review_shift_m IS NULL)))
);
