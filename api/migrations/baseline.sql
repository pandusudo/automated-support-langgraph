
CREATE TABLE document (
	title VARCHAR NOT NULL, 
	content VARCHAR NOT NULL, 
	source VARCHAR, 
	id SERIAL NOT NULL, 
	filename VARCHAR, 
	mime_type VARCHAR, 
	ingestion_version VARCHAR NOT NULL, 
	extraction_metadata JSON, 
	PRIMARY KEY (id)
)

;
CREATE INDEX ix_document_title ON document (title);
CREATE INDEX ix_document_source ON document (source);

CREATE TABLE delivery (
	key VARCHAR NOT NULL, 
	ticket_id VARCHAR NOT NULL, 
	status VARCHAR NOT NULL, 
	body VARCHAR NOT NULL, 
	PRIMARY KEY (key)
)

;
CREATE INDEX ix_delivery_ticket_id ON delivery (ticket_id);

CREATE TABLE ticketoutcome (
	ticket_id VARCHAR NOT NULL, 
	details JSON NOT NULL, 
	PRIMARY KEY (ticket_id)
)

;

CREATE TABLE ticket (
	id SERIAL NOT NULL, 
	title VARCHAR NOT NULL, 
	content VARCHAR NOT NULL, 
	source VARCHAR, 
	username VARCHAR, 
	ticket_id VARCHAR, 
	email VARCHAR, 
	status VARCHAR, 
	handoff_reason VARCHAR, 
	PRIMARY KEY (id)
)

;
CREATE INDEX ix_ticket_source ON ticket (source);
CREATE INDEX ix_ticket_title ON ticket (title);
CREATE INDEX ix_ticket_username ON ticket (username);
CREATE UNIQUE INDEX ix_ticket_ticket_id ON ticket (ticket_id);

CREATE TABLE documentembedding (
	chunk_metadata JSON, 
	chunk_index INTEGER NOT NULL, 
	start_offset INTEGER, 
	end_offset INTEGER, 
	id SERIAL NOT NULL, 
	document_id INTEGER NOT NULL, 
	embedding VECTOR(1536) NOT NULL, 
	content VARCHAR NOT NULL, 
	PRIMARY KEY (id), 
	UNIQUE (document_id, chunk_index), 
	FOREIGN KEY(document_id) REFERENCES document (id)
)

;
CREATE INDEX ix_documentembedding_document_id ON documentembedding (document_id);
