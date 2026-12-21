// Process entry point: `node dist/main.js` (or `node src/main.ts` in development).
import { usersExist } from './accounts.ts';
import { checkSchema, createAuth, isSchemaMismatch } from './auth.ts';
import { ConfigError, loadConfig } from './config.ts';
import { createPool, isDatabaseUnavailable, pingDatabase, waitForDatabase } from './db.ts';
import { log } from './log.ts';
import { cachedDatabaseCheck, createHandler, createHttpServer } from './server.ts';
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

// A database restart must not take the service down with it. An error from a lost connection that
// reaches the top is logged and the process keeps serving (requests answer 503 until the database
// is back). Anything else leaves the process in an unknown state, so it still exits.
function survivePostgresOutages(): void {
  process.on('unhandledRejection', (reason) => {
    if (isDatabaseUnavailable(reason)) {
      log.error('unhandled database error', { error: String(reason) });
      return;
    }
    log.error('unhandled rejection', { error: String(reason) });
    process.exit(1);
  });
  process.on('uncaughtException', (error) => {
    if (isDatabaseUnavailable(error)) {
      log.error('uncaught database error', { error: String(error) });
      return;
    }
    log.error('uncaught exception', { error: String(error), stack: error.stack });
    process.exit(1);
  });
}

async function main(): Promise<void> {
  survivePostgresOutages();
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
  const pool = createPool(config.databaseUrl, config.dbPoolMax);
  // One token per process. Several auth processes need OPENPHOTOS_SETUP_TOKEN set explicitly.
  const setupToken = config.setupToken ?? newToken();
  const auth = createAuth({ config, pool, setupToken });
  // The service is up before the database is: health says 503 and requests answer 503
  // `DATABASE_UNAVAILABLE` until it answers.
  const server = createHttpServer(config, createHandler(auth, undefined, pool), {
    databaseUp: cachedDatabaseCheck(() => pingDatabase(pool)),
  });
  let stopping = false;
  const shutdown = (signal: string) => {
    stopping = true;
    log.info(`Received ${signal}, shutting down`);
    server.close(() => {
      void pool.end().finally(() => process.exit(0));
    });
    setTimeout(() => process.exit(1), 10_000).unref();
  };
  process.on('SIGTERM', () => shutdown('SIGTERM'));
  process.on('SIGINT', () => shutdown('SIGINT'));
  server.listen(config.port, config.host, () => {
    log.info(`OpenPhotos auth listening on http://${config.host}:${config.port}`, { environment: config.environment });
  });

  // The database may still be starting (compose starts both at once) or restarting: wait for it
  // with backoff instead of exiting.
  const reachable = await waitForDatabase(pool, {
    stopped: () => stopping,
    onRetry: (attempt, delayMs) => {
      log.warn('Waiting for the database', { attempt, retryInMs: delayMs });
    },
  });
  if (!reachable) return;
  // Fail fast when the database is not at the Alembic head this release expects.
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
}

void main();
