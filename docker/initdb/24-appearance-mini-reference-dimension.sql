-- Mini references must use the pinned SigLIP 2 NaFlex embedding dimension.
DO $$ BEGIN
    ALTER TABLE appearance_queries ADD CONSTRAINT mini_reference_dimension
        CHECK (cardinality(embedding) = 1152);
EXCEPTION WHEN duplicate_object THEN NULL; END $$
