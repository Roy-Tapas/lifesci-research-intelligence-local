-- 003_passage_section_title.sql: keep the section title as written in the paper.
-- knowledge.passages.section holds only the normalised name (results, methods, ...).

ALTER TABLE knowledge.passages
    ADD COLUMN section_title text NOT NULL DEFAULT '';
