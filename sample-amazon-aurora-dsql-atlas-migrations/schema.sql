-- Desired state of the Pet Clinic schema.
-- Write plain PostgreSQL DDL here. Atlas plans the Aurora DSQL-specific
-- statements (for example, CREATE INDEX ASYNC) when it generates migrations.

CREATE TABLE "owner" (
  "id"        uuid        NOT NULL DEFAULT gen_random_uuid(),
  "name"      varchar(30) NOT NULL,
  "city"      varchar(80) NOT NULL,
  "telephone" varchar(20) NULL,
  PRIMARY KEY ("id")
);

CREATE INDEX "owner_city_idx" ON "owner" ("city");

CREATE TABLE "pet" (
  "id"         uuid        NOT NULL DEFAULT gen_random_uuid(),
  "name"       varchar(30) NOT NULL,
  "birth_date" date        NOT NULL,
  "owner_id"   uuid        NULL,
  "species"    varchar(30) NULL,
  PRIMARY KEY ("id")
);

CREATE INDEX "pet_owner_id_idx" ON "pet" ("owner_id");

CREATE TABLE "specialty" (
  "name" varchar(80) NOT NULL,
  PRIMARY KEY ("name")
);

CREATE TABLE "vet" (
  "id"   uuid        NOT NULL DEFAULT gen_random_uuid(),
  "name" varchar(30) NOT NULL,
  PRIMARY KEY ("id")
);

CREATE TABLE "specialty_to_vet" (
  "specialty" varchar(80) NOT NULL,
  "vet_id"    uuid        NOT NULL,
  PRIMARY KEY ("specialty", "vet_id")
);

CREATE INDEX "specialty_to_vet_vet_id_idx" ON "specialty_to_vet" ("vet_id");
