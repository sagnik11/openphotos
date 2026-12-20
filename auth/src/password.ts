// Password hashing for Better Auth (`emailAndPassword.password.hash` / `verify`).
//
// argon2id with the parameters the Python server used (OWASP Password Storage Cheat Sheet
// minimum, verify against its current version): m = 19456 KiB, t = 2, p = 1, 32-byte output,
// 16-byte salt, PHC string format. Hashes written by the old argon2-cffi code verify unchanged.
// Passwords are NFKC-normalized first, as before, so the same password typed on different
// keyboards and platforms verifies.
//
// @node-rs/argon2 (MIT) wraps the RustCrypto argon2 crate and ships prebuilt binaries for
// linux-x64 and linux-arm64 (glibc and musl), so nothing is compiled at install time. Hashing
// runs on the libuv thread pool (4 threads by default), which also bounds how many 19 MiB
// hashes run at once.
import { hash, verify } from '@node-rs/argon2';

// `Algorithm` is an ambient const enum in the package's typings, which isolated modules cannot
// read, so the value is spelled out: Argon2id = 2.
const ARGON2ID = 2 as const;

export const ARGON2_OPTIONS = {
  algorithm: ARGON2ID,
  memoryCost: 19456,
  timeCost: 2,
  parallelism: 1,
  outputLen: 32,
} as const;

export function normalizePassword(password: string): string {
  return password.normalize('NFKC');
}

export async function hashPassword(password: string): Promise<string> {
  // The cast is only for the const enum noted above.
  return hash(normalizePassword(password), ARGON2_OPTIONS as unknown as Parameters<typeof hash>[1]);
}

export async function verifyPassword({ hash: stored, password }: { hash: string; password: string }): Promise<boolean> {
  try {
    return await verify(stored, normalizePassword(password));
  } catch {
    // Malformed or non-argon2 hash: treat as a wrong password rather than a server error.
    return false;
  }
}
