-- Auditoria 9 (A9-06): o superusuário do PostgreSQL de teste só prepara o banco. O SQL do repositório (migrations e o
-- teste delas) roda como "migracao": sem superusuário, sem CREATEROLE, sem BYPASSRLS, sem os papéis que executam
-- programas ou leem arquivos do servidor (pg_execute_server_program, pg_read_server_files, pg_write_server_files).
-- CREATEDB porque o teste cria um banco descartável por cenário. Os papéis do Supabase já existem.
create role anon nologin;
create role authenticated nologin;
create role service_role nologin bypassrls;
create role migracao login nosuperuser createdb nocreaterole noreplication nobypassrls;
grant anon, authenticated, service_role to migracao;
create database teste owner migracao;
