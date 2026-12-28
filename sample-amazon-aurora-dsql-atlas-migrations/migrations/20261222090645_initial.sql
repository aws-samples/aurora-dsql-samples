-- atlas:txmode none

-- Create "owner" table
CREATE TABLE "owner" (
  "id" uuid NOT NULL DEFAULT gen_random_uuid(),
  "name" character varying(30) NOT NULL,
  "city" character varying(80) NOT NULL,
  "telephone" character varying(20) NULL,
  PRIMARY KEY ("id")
);
-- Create "pet" table
CREATE TABLE "pet" (
  "id" uuid NOT NULL DEFAULT gen_random_uuid(),
  "name" character varying(30) NOT NULL,
  "birth_date" date NOT NULL,
  "owner_id" uuid NULL,
  PRIMARY KEY ("id")
);
-- Create "specialty" table
CREATE TABLE "specialty" (
  "name" character varying(80) NOT NULL,
  PRIMARY KEY ("name")
);
-- Create "specialty_to_vet" table
CREATE TABLE "specialty_to_vet" (
  "specialty" character varying(80) NOT NULL,
  "vet_id" uuid NOT NULL,
  PRIMARY KEY ("specialty", "vet_id")
);
-- Create "vet" table
CREATE TABLE "vet" (
  "id" uuid NOT NULL DEFAULT gen_random_uuid(),
  "name" character varying(30) NOT NULL,
  PRIMARY KEY ("id")
);
