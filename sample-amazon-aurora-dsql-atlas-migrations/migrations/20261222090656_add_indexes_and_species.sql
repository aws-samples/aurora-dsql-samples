-- atlas:txmode none

-- Create index "owner_city_idx" to table: "owner"
CREATE INDEX ASYNC "owner_city_idx" ON "owner" ("city");
-- Modify "pet" table
ALTER TABLE "pet" ADD COLUMN "species" character varying(30) NULL;
-- Create index "pet_owner_id_idx" to table: "pet"
CREATE INDEX ASYNC "pet_owner_id_idx" ON "pet" ("owner_id");
-- Create index "specialty_to_vet_vet_id_idx" to table: "specialty_to_vet"
CREATE INDEX ASYNC "specialty_to_vet_vet_id_idx" ON "specialty_to_vet" ("vet_id");
