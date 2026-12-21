// The password policy (03-architecture.md section 7), moved from the Python server unchanged.
//
// At least 12 characters, at most 1024 (counted in code points after NFKC normalization), no
// composition rules. Refused when it is a common password, a keyboard or alphabet run, a short
// repeated pattern, a common word padded with digits and symbols, or the user's own email or
// name.
import { COMMON_PASSWORDS, COMMON_WORDS } from './common-passwords.ts';
import { normalizePassword } from './password.ts';

export const MIN_LENGTH = 12;
export const MAX_LENGTH = 1024;

export class PasswordPolicyError extends Error {
  readonly code: 'PASSWORD_TOO_SHORT' | 'PASSWORD_TOO_LONG' | 'PASSWORD_TOO_COMMON';

  constructor(code: PasswordPolicyError['code'], message: string) {
    super(message);
    this.code = code;
  }
}

const RUNS = [
  '1234567890',
  'abcdefghijklmnopqrstuvwxyz',
  'qwertyuiop',
  'asdfghjkl',
  'zxcvbnm',
  '1qaz2wsx3edc4rfv5tgb6yhn7ujm8ik9ol0p',
  'qazwsxedcrfvtgbyhnujmikolp',
];

const reverse = (value: string): string => [...value].reverse().join('');

/** True for keyboard rows and alphabet or digit runs, forwards or backwards, wrapping. */
function isRun(value: string): boolean {
  return RUNS.some((run) => run.repeat(3).includes(value) || reverse(run).repeat(3).includes(value));
}

/** True when the value is a pattern of up to 4 characters repeated ("abcabcabcabc"). */
function isRepeated(value: string): boolean {
  const chars = [...value];
  for (let size = 1; size <= 4; size++) {
    if (chars.every((char, i) => char === chars[i % size])) return true;
  }
  return false;
}

/** True when the letters are a common word, possibly repeated ("password", "dragondragon"). */
function isCommonWord(letters: string): boolean {
  if (!letters) return false;
  for (const word of COMMON_WORDS) {
    if (letters.length % word.length === 0 && word.repeat(letters.length / word.length) === letters) return true;
  }
  return false;
}

const lettersOnly = (value: string): string => value.replace(/[^a-z]/g, '');

/**
 * Case folding for the comparisons, close to Python's str.casefold() that the server used:
 * upper-casing first expands characters such as "ß" to "SS", so "paßword" compares as
 * "password". (Only for the checks; the hash still sees the NFKC-normalized password.)
 */
export const foldCase = (value: string): string => value.toUpperCase().toLowerCase();

/** Throws `PasswordPolicyError` when `password` is not acceptable. */
export function checkPolicy(password: string, { email = '', name = '' }: { email?: string; name?: string } = {}): void {
  const value = normalizePassword(password);
  const length = [...value].length;
  if (length < MIN_LENGTH) throw new PasswordPolicyError('PASSWORD_TOO_SHORT', `Use at least ${MIN_LENGTH} characters.`);
  if (length > MAX_LENGTH) throw new PasswordPolicyError('PASSWORD_TOO_LONG', `Use at most ${MAX_LENGTH} characters.`);

  const compact = foldCase(value).replace(/\s+/gu, '');
  const letters = lettersOnly(compact);
  const personal = new Set(
    [foldCase(email).split('@')[0] ?? '', foldCase(name)].map(lettersOnly).filter((p) => p.length >= 4),
  );

  if (
    COMMON_PASSWORDS.has(compact) ||
    isRun(compact) ||
    isRepeated(compact) ||
    isCommonWord(letters) ||
    (letters.length >= 4 && isRun(letters)) ||
    personal.has(letters)
  ) {
    throw new PasswordPolicyError('PASSWORD_TOO_COMMON', 'This password is too easy to guess. Try a few unrelated words.');
  }
}
