-- A deduplicated document may have been uploaded in multiple chats.
ALTER TABLE studio_document_grant ADD COLUMN source_message_id uuid
 REFERENCES studio_attachment(message_id) ON DELETE CASCADE;
