import { describe, expect, it } from 'vitest';
import { ARGON2_OPTIONS, hashPassword, normalizePassword, verifyPassword } from '../../src/password.ts';

// Hashes written by the Python server (argon2-cffi, same parameters) before this change.
const PYTHON_HASHES = [
  {
    password: 'lantern-orchard-copper-91',
    hash: '$argon2id$v=19$m=19456,t=2,p=1$zSi7UsBPtJKBLfmABQamTA$S8fXiA2noduiPM95OBbS1EwPQXFiCRjRMAspYpQOvmc',
  },
  {
    // Fullwidth letters and digit: NFKC turns them into "pass-word-lantern-7".
    password: 'ｐａｓｓ-word-lantern-７',
    hash: '$argon2id$v=19$m=19456,t=2,p=1$NKPPS1YStAxJix5hdUrNgQ$oxV7EQLiYUsrtJoUCMXtPminLVej8nRsfnKLa/6Y2hs',
  },
];

describe('password hashing', () => {
  it('uses argon2id with the OP-011 parameters', async () => {
    const hash = await hashPassword('lantern-orchard-copper-91');
    expect(hash).toMatch(/^\$argon2id\$v=19\$m=19456,t=2,p=1\$[A-Za-z0-9+/]{22}\$[A-Za-z0-9+/]{43}$/);
    expect(ARGON2_OPTIONS).toMatchObject({ memoryCost: 19456, timeCost: 2, parallelism: 1, outputLen: 32 });
  });

  it('salts every hash', async () => {
    expect(await hashPassword('same-password-twice')).not.toBe(await hashPassword('same-password-twice'));
  });

  it('verifies the right password and refuses a wrong one', async () => {
    const hash = await hashPassword('lantern-orchard-copper-91');
    expect(await verifyPassword({ hash, password: 'lantern-orchard-copper-91' })).toBe(true);
    expect(await verifyPassword({ hash, password: 'lantern-orchard-copper-92' })).toBe(false);
  });

  it.each(PYTHON_HASHES)('verifies hashes written by the Python server ($hash)', async ({ password, hash }) => {
    expect(await verifyPassword({ hash, password })).toBe(true);
    expect(await verifyPassword({ hash, password: `${password}x` })).toBe(false);
  });

  it('normalizes with NFKC before hashing', async () => {
    expect(normalizePassword('ｐａｓｓ')).toBe('pass');
    const hash = await hashPassword('ｐａｓｓ-word-lantern-７');
    expect(await verifyPassword({ hash, password: 'pass-word-lantern-7' })).toBe(true);
  });

  it.each(['', 'not-a-hash', '$2b$12$abcdefghijklmnopqrstuuabcdefghijklmnopqrstuvwxyz01234', '$argon2id$v=19$m=19456,t=2,p=1$broken'])(
    'treats a malformed stored hash as a wrong password (%s)',
    async (hash) => {
      expect(await verifyPassword({ hash, password: 'anything-at-all-1' })).toBe(false);
    },
  );
});
