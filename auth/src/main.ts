// Process entry point: `node dist/main.js` (or `node src/main.ts` in development).
import { usersExist } from './accounts.ts';
import { checkSchema, createAuth, isSchemaMismatch } from './auth.ts';
import { ConfigError, loadConfig } from './config.ts';
import { createPool } from './db.ts';
import { log } from './log.ts';
import { createHandler, createHttpServer } from './server.ts';
import { newToken } from './tokens.ts';

async function announceSetup(pool: ReturnType<typeof createPool>, required: boolean, pinned: boolean, token: string): Promise<void> {
  if (!required) return;
  try {
    if (await usersExist(pool)) return;
  } catch (error) {
    log.warn('Could not check whether first-run setup is done', { error: String(error) });
  }
  if (pinned) log.warn('First-run setup is open. Use the token from OPENPHOTOS_SETUP_TOKEN.');
  else log.warn(`First-run setup is open. Setup token: ${token} (valid until the owner account exists)`);
}

async function main(): Promise<void> {
  let config;
  try {
    config = loadConfig();
  } catch (error) {
    if (error instanceof ConfigError) {
      log.error(`Configuration error: ${error.message}`);
      process.exit(2);
    }
    throw error;
  }
  const pool = createPool(config.databaseUrl);
  // One token per process. Several auth processes need OPENPHOTOS_SETUP_TOKEN set explicitly.
  const setupToken = config.setupToken ?? newToken();
  const auth = createAuth({ config, pool, setupToken });
  const server = createHttpServer(config, createHandler(auth));
  server.listen(config.port, config.host, () => {
    log.info(`OpenPhotos auth listening on http://${config.host}:${config.port}`, { environment: config.environment });
  });
  // Fail fast when the database is not at the Alembic head this release expects. (An unreachable
  // database is only logged: Better Auth checks again at the first query.)
  try {
    await checkSchema(auth);
  } catch (error) {
    if (isSchemaMismatch(error)) {
      log.error('The database schema does not match this auth service. Run the server migrations (alembic upgrade head).', {
        error: String(error),
      });
      process.exit(3);
    }
    log.warn('Could not check the database schema', { error: String(error) });
  }
  await announceSetup(pool, config.setupTokenRequired, config.setupToken !== null, setupToken);

  const shutdown = (signal: string) => {
    log.info(`Received ${signal}, shutting down`);
    server.close(() => {
      void pool.end().finally(() => process.exit(0));
    });
    setTimeout(() => process.exit(1), 10_000).unref();
  };
  process.on('SIGTERM', () => shutdown('SIGTERM'));
  process.on('SIGINT', () => shutdown('SIGINT'));
}

void main();
