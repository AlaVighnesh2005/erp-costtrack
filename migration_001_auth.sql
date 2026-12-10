-- Run ONCE when deploying the auth refactor.
-- 1) The `sessions` table is created automatically at startup (metadata.create_all). Nothing to do.
-- 2) The old login forced role='admin' for EVERY Oracle user on every login. Reset those rows:
BEGIN;
UPDATE users
SET role = CASE lower(user_id)
             WHEN 'oracle_curtis.feitty' THEN 'admin'
             WHEN 'oracle_ramya.dm'      THEN 'foreman'
             ELSE 'pending'                       -- an admin assigns real roles in the Users screen
           END
WHERE user_id LIKE 'oracle\_%' ESCAPE '\';
COMMIT;
