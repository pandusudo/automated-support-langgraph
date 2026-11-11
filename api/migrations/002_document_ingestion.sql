BEGIN;
ALTER TABLE document ADD COLUMN filename VARCHAR;
ALTER TABLE document ADD COLUMN mime_type VARCHAR;
ALTER TABLE document ADD COLUMN ingestion_version VARCHAR NOT NULL DEFAULT 'legacy_chunk';
ALTER TABLE document ADD COLUMN extraction_metadata JSON DEFAULT '{"warnings":["Legacy chunk only; full source text unavailable"]}';
ALTER TABLE document ALTER COLUMN ingestion_version SET DEFAULT 'structure-v1';
ALTER TABLE documentembedding ADD COLUMN chunk_index INTEGER;
ALTER TABLE documentembedding ADD COLUMN chunk_metadata JSON;
ALTER TABLE documentembedding ADD COLUMN start_offset INTEGER;
ALTER TABLE documentembedding ADD COLUMN end_offset INTEGER;
WITH numbered AS (SELECT id, row_number() OVER (PARTITION BY document_id ORDER BY id)-1 AS idx FROM documentembedding)
UPDATE documentembedding SET chunk_index=numbered.idx FROM numbered WHERE documentembedding.id=numbered.id;
ALTER TABLE documentembedding ALTER COLUMN chunk_index SET NOT NULL;
ALTER TABLE documentembedding ADD UNIQUE(document_id, chunk_index);
COMMIT;
