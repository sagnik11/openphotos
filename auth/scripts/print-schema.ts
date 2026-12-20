// Prints the tables and columns Better Auth expects with this configuration, as a reference for
// the Alembic migration (server/migrations). Needs no database: `node scripts/print-schema.ts`.
import { getAuthTables } from 'better-auth/db';
import { authOptions } from '../src/auth.ts';
import { loadConfig } from '../src/config.ts';
import { createPool } from '../src/db.ts';

const config = loadConfig({ ...process.env, BETTER_AUTH_SECRET: 'schema-printer-'.padEnd(40, 'x') });
const pool = createPool(config.databaseUrl);
const tables = getAuthTables(authOptions({ config, pool, setupToken: 'unused-setup-token' }));
for (const table of Object.values(tables)) {
  console.log(table.modelName);
  for (const [key, field] of Object.entries(table.fields)) {
    const flags = [
      field.type,
      field.required ? 'required' : 'optional',
      field.unique ? 'unique' : '',
      field.index ? 'index' : '',
      field.references ? `-> ${field.references.model}.${field.references.field} (${field.references.onDelete ?? 'cascade'})` : '',
      field.defaultValue !== undefined ? 'default' : '',
      field.bigint ? 'bigint' : '',
    ].filter(Boolean);
    console.log(`  ${field.fieldName ?? key} (${key}): ${flags.join(', ')}`);
  }
}
await pool.end();
