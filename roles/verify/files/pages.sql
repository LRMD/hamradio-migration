-- Per-page fingerprint: latest revision id + sha1 of its main-slot content.
-- Uses slots/content (present in MW 1.40 and 1.47); revision.rev_sha1 was dropped in MW 1.45.
SELECT p.page_namespace, CAST(p.page_title AS CHAR), p.page_latest, CAST(c.content_sha1 AS CHAR)
FROM page p
JOIN slots s       ON s.slot_revision_id = p.page_latest
JOIN slot_roles r  ON r.role_id = s.slot_role_id AND r.role_name = 'main'
JOIN content c     ON c.content_id = s.slot_content_id
ORDER BY 1, 2;
