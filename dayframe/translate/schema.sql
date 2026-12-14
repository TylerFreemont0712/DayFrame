-- Translation workbench schema (D-130), version 1.
-- Table and column names match LocForge's workspace at its revision 0005, so a LocForge
-- database is migrated by copying it. Change it only with a new step in workbench/db.py.

CREATE TABLE drafts (
	id INTEGER NOT NULL,
	entity VARCHAR(60) NOT NULL,
	entity_id INTEGER NOT NULL,
	actor VARCHAR(120) NOT NULL,
	content JSON NOT NULL,
	updated_at DATETIME NOT NULL,
	CONSTRAINT pk_drafts PRIMARY KEY (id),
	CONSTRAINT uq_drafts_entity_entity_id_actor UNIQUE (entity, entity_id, actor)
);

CREATE TABLE projects (
	id INTEGER NOT NULL,
	name VARCHAR(200) NOT NULL,
	slug VARCHAR(100) NOT NULL,
	direction VARCHAR(8) NOT NULL,
	config_json JSON NOT NULL,
	config_hash VARCHAR(64) NOT NULL,
	archived BOOLEAN NOT NULL,
	created_at DATETIME NOT NULL,
	updated_at DATETIME NOT NULL, client VARCHAR(200), description TEXT, color VARCHAR(7), due_date VARCHAR(10),
	CONSTRAINT pk_projects PRIMARY KEY (id),
	CONSTRAINT ck_projects_direction CHECK (direction IN ('ja>en', 'en>ja', 'both')),
	CONSTRAINT uq_projects_name UNIQUE (name),
	CONSTRAINT uq_projects_slug UNIQUE (slug)
);

CREATE TABLE settings (
	"key" VARCHAR(100) NOT NULL,
	value JSON NOT NULL,
	updated_at DATETIME NOT NULL,
	CONSTRAINT pk_settings PRIMARY KEY ("key")
);

CREATE TABLE documents (
	id INTEGER NOT NULL,
	project_id INTEGER NOT NULL,
	name VARCHAR(500) NOT NULL,
	source_path TEXT,
	format VARCHAR(20) NOT NULL,
	encoding VARCHAR(40),
	sha256 VARCHAR(64),
	archived BOOLEAN NOT NULL,
	created_at DATETIME NOT NULL, profile JSON, current_version INTEGER DEFAULT '0' NOT NULL, due_date VARCHAR(10), note TEXT,
	CONSTRAINT pk_documents PRIMARY KEY (id),
	CONSTRAINT fk_documents_project_id_projects FOREIGN KEY(project_id) REFERENCES projects (id) ON DELETE RESTRICT,
	CONSTRAINT uq_documents_project_id_name UNIQUE (project_id, name)
);

CREATE TABLE events (
	id INTEGER NOT NULL PRIMARY KEY AUTOINCREMENT,
	at DATETIME NOT NULL,
	actor VARCHAR(120) NOT NULL,
	kind VARCHAR(60) NOT NULL,
	entity VARCHAR(60) NOT NULL,
	entity_id INTEGER,
	project_id INTEGER,
	payload JSON NOT NULL,
	CONSTRAINT fk_events_project_id_projects FOREIGN KEY(project_id) REFERENCES projects (id) ON DELETE SET NULL
);

CREATE TABLE segments (
	id INTEGER NOT NULL,
	document_id INTEGER NOT NULL,
	string_key VARCHAR(500) NOT NULL,
	ordinal INTEGER NOT NULL,
	source_lang VARCHAR(2) NOT NULL,
	source_raw TEXT NOT NULL,
	source_match TEXT NOT NULL,
	source_hash VARCHAR(64) NOT NULL,
	context_json JSON NOT NULL,
	max_length INTEGER,
	length_unit VARCHAR(20),
	archived BOOLEAN NOT NULL,
	created_at DATETIME NOT NULL, context_class VARCHAR(30), context_confidence INTEGER, context_reasons JSON, speaker VARCHAR(200), locator JSON, previous_source TEXT,
	CONSTRAINT pk_segments PRIMARY KEY (id),
	CONSTRAINT ck_segments_source_lang CHECK (source_lang IN ('ja', 'en')),
	CONSTRAINT fk_segments_document_id_documents FOREIGN KEY(document_id) REFERENCES documents (id) ON DELETE RESTRICT,
	CONSTRAINT uq_segments_document_id_string_key UNIQUE (document_id, string_key)
);

CREATE TABLE translations (
	id INTEGER NOT NULL,
	segment_id INTEGER NOT NULL,
	target TEXT NOT NULL,
	origin VARCHAR(40) NOT NULL,
	status VARCHAR(20) NOT NULL,
	confidence INTEGER,
	revision INTEGER NOT NULL,
	updated_by VARCHAR(120) NOT NULL,
	updated_at DATETIME NOT NULL, source_hash VARCHAR(64), breakdown JSON,
	CONSTRAINT pk_translations PRIMARY KEY (id),
	CONSTRAINT ck_translations_status CHECK (status IN ('draft', 'needs_review', 'approved', 'stale', 'blocked')),
	CONSTRAINT ck_translations_revision_positive CHECK (revision >= 1),
	CONSTRAINT fk_translations_segment_id_segments FOREIGN KEY(segment_id) REFERENCES segments (id) ON DELETE RESTRICT,
	CONSTRAINT uq_translations_segment_id UNIQUE (segment_id)
);

CREATE TABLE translation_revisions (
	id INTEGER NOT NULL,
	translation_id INTEGER NOT NULL,
	revision INTEGER NOT NULL,
	target TEXT NOT NULL,
	origin VARCHAR(40) NOT NULL,
	status VARCHAR(20) NOT NULL,
	actor VARCHAR(120) NOT NULL,
	reason TEXT,
	created_at DATETIME NOT NULL,
	CONSTRAINT pk_translation_revisions PRIMARY KEY (id),
	CONSTRAINT fk_translation_revisions_translation_id_translations FOREIGN KEY(translation_id) REFERENCES translations (id) ON DELETE RESTRICT,
	CONSTRAINT uq_translation_revisions_translation_id_revision UNIQUE (translation_id, revision)
);

CREATE TABLE glossaries (
	id INTEGER NOT NULL,
	name VARCHAR(200) NOT NULL,
	scope_level INTEGER NOT NULL,
	priority INTEGER NOT NULL,
	description TEXT,
	archived BOOLEAN NOT NULL,
	created_at DATETIME NOT NULL,
	CONSTRAINT pk_glossaries PRIMARY KEY (id),
	CONSTRAINT ck_glossaries_scope_level CHECK (scope_level BETWEEN 0 AND 4),
	CONSTRAINT uq_glossaries_name UNIQUE (name)
);

CREATE TABLE concepts (
	id INTEGER NOT NULL,
	glossary_id INTEGER NOT NULL,
	category VARCHAR(40) NOT NULL,
	pos VARCHAR(20),
	dnt BOOLEAN NOT NULL,
	max_length INTEGER,
	length_unit VARCHAR(20),
	notes TEXT,
	priority INTEGER NOT NULL,
	status VARCHAR(20) NOT NULL,
	revision INTEGER NOT NULL,
	created_by VARCHAR(120) NOT NULL,
	updated_by VARCHAR(120) NOT NULL,
	created_at DATETIME NOT NULL,
	updated_at DATETIME NOT NULL,
	CONSTRAINT pk_concepts PRIMARY KEY (id),
	CONSTRAINT ck_concepts_status CHECK (status IN ('candidate', 'approved', 'deprecated')),
	CONSTRAINT ck_concepts_revision_positive CHECK (revision >= 1),
	CONSTRAINT fk_concepts_glossary_id_glossaries FOREIGN KEY(glossary_id) REFERENCES glossaries (id) ON DELETE RESTRICT
);

CREATE TABLE glossary_snapshots (
	id INTEGER NOT NULL,
	project_id INTEGER NOT NULL,
	content_hash VARCHAR(64) NOT NULL,
	entry_count INTEGER NOT NULL,
	created_by VARCHAR(120) NOT NULL,
	created_at DATETIME NOT NULL,
	CONSTRAINT pk_glossary_snapshots PRIMARY KEY (id),
	CONSTRAINT fk_glossary_snapshots_project_id_projects FOREIGN KEY(project_id) REFERENCES projects (id) ON DELETE RESTRICT,
	CONSTRAINT uq_glossary_snapshots_project_id_content_hash UNIQUE (project_id, content_hash)
);

CREATE TABLE project_glossaries (
	project_id INTEGER NOT NULL,
	glossary_id INTEGER NOT NULL,
	enabled BOOLEAN NOT NULL,
	CONSTRAINT pk_project_glossaries PRIMARY KEY (project_id, glossary_id),
	CONSTRAINT fk_project_glossaries_glossary_id_glossaries FOREIGN KEY(glossary_id) REFERENCES glossaries (id) ON DELETE CASCADE,
	CONSTRAINT fk_project_glossaries_project_id_projects FOREIGN KEY(project_id) REFERENCES projects (id) ON DELETE CASCADE
);

CREATE TABLE snapshot_entries (
	snapshot_id INTEGER NOT NULL,
	concept_id INTEGER NOT NULL,
	entry JSON NOT NULL,
	CONSTRAINT pk_snapshot_entries PRIMARY KEY (snapshot_id, concept_id),
	CONSTRAINT fk_snapshot_entries_snapshot_id_glossary_snapshots FOREIGN KEY(snapshot_id) REFERENCES glossary_snapshots (id) ON DELETE CASCADE
);

CREATE TABLE term_changes (
	id INTEGER NOT NULL,
	concept_id INTEGER NOT NULL,
	revision INTEGER NOT NULL,
	"before" JSON,
	"after" JSON NOT NULL,
	actor VARCHAR(120) NOT NULL,
	reason TEXT,
	at DATETIME NOT NULL,
	CONSTRAINT pk_term_changes PRIMARY KEY (id),
	CONSTRAINT fk_term_changes_concept_id_concepts FOREIGN KEY(concept_id) REFERENCES concepts (id) ON DELETE RESTRICT
);

CREATE TABLE term_forms (
	id INTEGER NOT NULL,
	concept_id INTEGER NOT NULL,
	ordinal INTEGER NOT NULL,
	lang VARCHAR(2) NOT NULL,
	text VARCHAR(500) NOT NULL,
	match_form VARCHAR(500) NOT NULL,
	reading VARCHAR(500),
	romanization VARCHAR(500),
	usage VARCHAR(20) NOT NULL,
	match_mode VARCHAR(10) NOT NULL,
	case_sensitive BOOLEAN NOT NULL,
	notes TEXT,
	CONSTRAINT pk_term_forms PRIMARY KEY (id),
	CONSTRAINT ck_term_forms_lang CHECK (lang IN ('ja', 'en')),
	CONSTRAINT ck_term_forms_match_mode CHECK (match_mode IN ('exact', 'lemma', 'regex')),
	CONSTRAINT ck_term_forms_usage CHECK (usage IN ('preferred', 'allowed', 'forbidden')),
	CONSTRAINT fk_term_forms_concept_id_concepts FOREIGN KEY(concept_id) REFERENCES concepts (id) ON DELETE CASCADE
);

CREATE TABLE edit_events (
	id INTEGER NOT NULL,
	translation_id INTEGER NOT NULL,
	segment_id INTEGER NOT NULL,
	"before" TEXT NOT NULL,
	"after" TEXT NOT NULL,
	before_origin VARCHAR(40) NOT NULL,
	diff JSON NOT NULL,
	actor VARCHAR(120) NOT NULL,
	at DATETIME NOT NULL,
	CONSTRAINT pk_edit_events PRIMARY KEY (id)
);

CREATE TABLE jobs (
	id INTEGER NOT NULL,
	project_id INTEGER NOT NULL,
	kind VARCHAR(30) NOT NULL,
	document_id INTEGER,
	snapshot_id INTEGER,
	tm_watermark INTEGER NOT NULL,
	config_hash VARCHAR(64) NOT NULL,
	inputs JSON NOT NULL,
	status VARCHAR(20) NOT NULL,
	result_hash VARCHAR(64),
	summary JSON NOT NULL,
	created_by VARCHAR(120) NOT NULL,
	created_at DATETIME NOT NULL,
	finished_at DATETIME,
	CONSTRAINT pk_jobs PRIMARY KEY (id),
	CONSTRAINT fk_jobs_project_id_projects FOREIGN KEY(project_id) REFERENCES projects (id) ON DELETE RESTRICT
);

CREATE TABLE pattern_rules (
	id INTEGER NOT NULL,
	project_id INTEGER NOT NULL,
	name VARCHAR(200) NOT NULL,
	direction VARCHAR(5) NOT NULL,
	source_regex TEXT NOT NULL,
	target_template TEXT NOT NULL,
	slots JSON NOT NULL,
	priority INTEGER NOT NULL,
	active BOOLEAN NOT NULL,
	notes TEXT,
	revision INTEGER NOT NULL,
	created_by VARCHAR(120) NOT NULL,
	updated_by VARCHAR(120) NOT NULL,
	created_at DATETIME NOT NULL,
	updated_at DATETIME NOT NULL,
	CONSTRAINT pk_pattern_rules PRIMARY KEY (id),
	CONSTRAINT ck_pattern_rules_direction CHECK (direction IN ('ja>en', 'en>ja')),
	CONSTRAINT ck_pattern_rules_revision_positive CHECK (revision >= 1),
	CONSTRAINT fk_pattern_rules_project_id_projects FOREIGN KEY(project_id) REFERENCES projects (id) ON DELETE RESTRICT
);

CREATE TABLE proposals (
	id INTEGER NOT NULL,
	project_id INTEGER,
	kind VARCHAR(30) NOT NULL,
	entity VARCHAR(30) NOT NULL,
	entity_id INTEGER,
	payload JSON NOT NULL,
	author VARCHAR(120) NOT NULL,
	base_revision INTEGER,
	source_hash VARCHAR(64),
	qa JSON NOT NULL,
	confidence INTEGER,
	self_confidence INTEGER,
	status VARCHAR(20) NOT NULL,
	reviewer VARCHAR(120),
	reviewed_at DATETIME,
	reason TEXT,
	created_at DATETIME NOT NULL,
	CONSTRAINT pk_proposals PRIMARY KEY (id),
	CONSTRAINT ck_proposals_status CHECK (status IN ('pending', 'accepted', 'rejected', 'superseded')),
	CONSTRAINT fk_proposals_project_id_projects FOREIGN KEY(project_id) REFERENCES projects (id) ON DELETE RESTRICT
);

CREATE TABLE term_candidates (
	id INTEGER NOT NULL,
	project_id INTEGER NOT NULL,
	lang VARCHAR(2) NOT NULL,
	text VARCHAR(500) NOT NULL,
	match_form VARCHAR(500) NOT NULL,
	score FLOAT NOT NULL,
	frequency INTEGER NOT NULL,
	features JSON NOT NULL,
	kwic JSON NOT NULL,
	proposed_target VARCHAR(500),
	evidence JSON NOT NULL,
	status VARCHAR(20) NOT NULL,
	created_at DATETIME NOT NULL,
	updated_at DATETIME NOT NULL,
	CONSTRAINT pk_term_candidates PRIMARY KEY (id),
	CONSTRAINT ck_term_candidates_status CHECK (status IN ('new', 'accepted', 'rejected')),
	CONSTRAINT fk_term_candidates_project_id_projects FOREIGN KEY(project_id) REFERENCES projects (id) ON DELETE RESTRICT,
	CONSTRAINT uq_term_candidates_project_id_lang_match_form UNIQUE (project_id, lang, match_form)
);

CREATE TABLE tm_units (
	id INTEGER NOT NULL,
	project_id INTEGER,
	ja_text TEXT NOT NULL,
	en_text TEXT NOT NULL,
	ja_match TEXT NOT NULL,
	en_match TEXT NOT NULL,
	ja_hash VARCHAR(64) NOT NULL,
	en_hash VARCHAR(64) NOT NULL,
	context_key VARCHAR(300) NOT NULL,
	origin VARCHAR(40) NOT NULL,
	orig_direction VARCHAR(5) NOT NULL,
	segment_id INTEGER,
	approved_by VARCHAR(120) NOT NULL,
	created_seq INTEGER NOT NULL,
	retired_seq INTEGER,
	created_at DATETIME NOT NULL,
	CONSTRAINT pk_tm_units PRIMARY KEY (id),
	CONSTRAINT fk_tm_units_project_id_projects FOREIGN KEY(project_id) REFERENCES projects (id) ON DELETE RESTRICT
);

CREATE TABLE document_versions (
	id INTEGER NOT NULL,
	document_id INTEGER NOT NULL,
	version INTEGER NOT NULL,
	format VARCHAR(20) NOT NULL,
	encoding VARCHAR(40),
	sha256 VARCHAR(64) NOT NULL,
	profile JSON NOT NULL,
	content BLOB NOT NULL,
	summary JSON NOT NULL,
	created_by VARCHAR(120) NOT NULL,
	created_at DATETIME NOT NULL,
	CONSTRAINT pk_document_versions PRIMARY KEY (id),
	CONSTRAINT fk_document_versions_document_id_documents FOREIGN KEY(document_id) REFERENCES documents (id) ON DELETE RESTRICT,
	CONSTRAINT uq_document_versions_document_id_version UNIQUE (document_id, version)
);

CREATE TABLE job_results (
	job_id INTEGER NOT NULL,
	segment_id INTEGER NOT NULL,
	source TEXT NOT NULL,
	source_hash VARCHAR(64) NOT NULL,
	origin VARCHAR(40) NOT NULL,
	target TEXT,
	confidence INTEGER NOT NULL,
	breakdown JSON NOT NULL,
	applied BOOLEAN NOT NULL,
	CONSTRAINT pk_job_results PRIMARY KEY (job_id, segment_id),
	CONSTRAINT fk_job_results_job_id_jobs FOREIGN KEY(job_id) REFERENCES jobs (id) ON DELETE CASCADE
);

CREATE TABLE queries (
	id INTEGER NOT NULL,
	segment_id INTEGER NOT NULL,
	question TEXT NOT NULL,
	answer TEXT,
	status VARCHAR(20) NOT NULL,
	author VARCHAR(120) NOT NULL,
	answered_by VARCHAR(120),
	created_at DATETIME NOT NULL,
	answered_at DATETIME,
	CONSTRAINT pk_queries PRIMARY KEY (id),
	CONSTRAINT ck_queries_status CHECK (status IN ('open', 'answered', 'closed')),
	CONSTRAINT fk_queries_segment_id_segments FOREIGN KEY(segment_id) REFERENCES segments (id) ON DELETE RESTRICT
);

CREATE TABLE segment_flags (
	id INTEGER NOT NULL,
	segment_id INTEGER NOT NULL,
	flag VARCHAR(30) NOT NULL,
	reason TEXT,
	detail JSON NOT NULL,
	set_by VARCHAR(120) NOT NULL,
	at DATETIME NOT NULL,
	CONSTRAINT pk_segment_flags PRIMARY KEY (id),
	CONSTRAINT fk_segment_flags_segment_id_segments FOREIGN KEY(segment_id) REFERENCES segments (id) ON DELETE CASCADE,
	CONSTRAINT uq_segment_flags_segment_id_flag UNIQUE (segment_id, flag)
);

CREATE INDEX ix_events_entity_entity_id ON events (entity, entity_id);

CREATE INDEX ix_events_project_id_id ON events (project_id, id);

CREATE INDEX ix_segments_document_id_ordinal ON segments (document_id, ordinal);

CREATE INDEX ix_segments_source_hash ON segments (source_hash);

CREATE INDEX ix_translations_status ON translations (status);

CREATE INDEX ix_concepts_glossary_id_status ON concepts (glossary_id, status);

CREATE INDEX ix_term_changes_concept_id ON term_changes (concept_id);

CREATE INDEX ix_term_forms_concept_id ON term_forms (concept_id);

CREATE INDEX ix_term_forms_lang_match_form ON term_forms (lang, match_form);

CREATE INDEX ix_edit_events_segment_id ON edit_events (segment_id);

CREATE INDEX ix_jobs_project_id ON jobs (project_id);

CREATE INDEX ix_pattern_rules_project_id ON pattern_rules (project_id);

CREATE INDEX ix_proposals_entity_entity_id ON proposals (entity, entity_id);

CREATE INDEX ix_proposals_project_id_status ON proposals (project_id, status);

CREATE INDEX ix_tm_units_en_hash ON tm_units (en_hash);

CREATE INDEX ix_tm_units_ja_hash ON tm_units (ja_hash);

CREATE INDEX ix_tm_units_project_id ON tm_units (project_id);

CREATE INDEX ix_tm_units_segment_id ON tm_units (segment_id);

CREATE INDEX ix_queries_segment_id ON queries (segment_id);

CREATE INDEX ix_segment_flags_flag ON segment_flags (flag);

CREATE INDEX ix_segments_context_class ON segments (context_class);

CREATE INDEX ix_tm_units_created_seq ON tm_units (created_seq);

CREATE INDEX ix_tm_units_retired_seq ON tm_units (retired_seq);

CREATE INDEX ix_tm_units_origin ON tm_units (origin);
