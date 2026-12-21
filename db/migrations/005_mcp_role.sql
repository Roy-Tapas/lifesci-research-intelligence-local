-- 005_mcp_role.sql: read-only database role for the MCP retrieval service.
-- Closes the open item in docs/adr/0006-knowledge-app-schemas-embedding-1536.md and is
-- described in docs/adr/0014-mcp-readonly-role-and-transport.md.
--
-- The role may read knowledge and nothing else: no write on knowledge, no access to app.
-- No password is set here. scripts/provision_mcp_role.py sets one and writes it to .env.
-- Roles belong to the whole server, and tests run this file in many throwaway databases,
-- so everything below can be repeated.

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'lifesci_mcp') THEN
        CREATE ROLE lifesci_mcp LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOREPLICATION;
    END IF;
    EXECUTE format('GRANT CONNECT ON DATABASE %I TO lifesci_mcp', current_database());
END
$$;

-- Even if a grant is added by mistake later, a session of this role cannot write.
ALTER ROLE lifesci_mcp SET default_transaction_read_only = on;

-- Nothing on app, whatever PUBLIC or earlier grants say.
REVOKE ALL ON SCHEMA app FROM lifesci_mcp;
REVOKE ALL ON ALL TABLES IN SCHEMA app FROM lifesci_mcp;
REVOKE ALL ON ALL SEQUENCES IN SCHEMA app FROM lifesci_mcp;

-- Read knowledge only. The vector and pg_textsearch operators live in public.
GRANT USAGE ON SCHEMA knowledge TO lifesci_mcp;
GRANT SELECT ON ALL TABLES IN SCHEMA knowledge TO lifesci_mcp;
ALTER DEFAULT PRIVILEGES IN SCHEMA knowledge GRANT SELECT ON TABLES TO lifesci_mcp;
GRANT USAGE ON SCHEMA public TO lifesci_mcp;
REVOKE CREATE ON SCHEMA public FROM lifesci_mcp;
