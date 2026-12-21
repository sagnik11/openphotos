// The same cases as the Python policy tests this module replaces.
import { describe, expect, it } from 'vitest';
import { PasswordPolicyError, checkPolicy } from '../../src/policy.ts';

function codeOf(password: string, email = 'maya.smith@example.test', name = 'Maya Smith'): string | null {
  try {
    checkPolicy(password, { email, name });
    return null;
  } catch (error) {
    if (error instanceof PasswordPolicyError) return error.code;
    throw error;
  }
}

describe('password policy', () => {
  it.each(['lantern-orchard-copper-91', 'harbour violet tandem', 'correct-kayak-lantern-77', 'Zq8!vR2#mL5@', 'élan vital brûlé crème'])(
    'accepts %s',
    (password) => {
      expect(codeOf(password, 'maya@example.test', 'Maya')).toBeNull();
    },
  );

  it.each([
    ['short-pw-1', 'PASSWORD_TOO_SHORT'],
    ['x'.repeat(1025), 'PASSWORD_TOO_LONG'],
    ['password1234', 'PASSWORD_TOO_COMMON'],
    ['Password1234!', 'PASSWORD_TOO_COMMON'],
    ['P A S S W O R D 2026', 'PASSWORD_TOO_COMMON'],
    ['dragondragon99', 'PASSWORD_TOO_COMMON'],
    ['123456789012', 'PASSWORD_TOO_COMMON'],
    ['qwertyuiop12', 'PASSWORD_TOO_COMMON'],
    ['abcdefghijklmnop', 'PASSWORD_TOO_COMMON'],
    ['zyxwvutsrqpo', 'PASSWORD_TOO_COMMON'],
    ['aaaaaaaaaaaa', 'PASSWORD_TOO_COMMON'],
    ['abcabcabcabc', 'PASSWORD_TOO_COMMON'],
    ['1q2w3e4r5t6y', 'PASSWORD_TOO_COMMON'],
    ['openphotos2026!', 'PASSWORD_TOO_COMMON'],
    ['mayasmith-2026', 'PASSWORD_TOO_COMMON'],
    ['Maya Smith 1990', 'PASSWORD_TOO_COMMON'],
    // Case folding as Python's casefold(): "ß" compares as "ss".
    ['paßword123456', 'PASSWORD_TOO_COMMON'],
    ['PASSWORD123456', 'PASSWORD_TOO_COMMON'],
  ])('refuses %s with %s', (password, code) => {
    expect(codeOf(password)).toBe(code);
  });

  it('counts characters, not bytes or UTF-16 units', () => {
    expect(codeOf('ありがとうございます日本', '', '')).toBeNull(); // 12 characters
    expect(codeOf('ありがとうございます日', '', '')).toBe('PASSWORD_TOO_SHORT'); // 11
    expect(codeOf('🦊🦊🦊🦊🦊🦊🌲🌲🌲🌲🌲', '', '')).toBe('PASSWORD_TOO_SHORT'); // 11 code points, 22 UTF-16 units
  });
});
