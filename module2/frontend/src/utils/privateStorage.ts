let verifiedUserId: string | null = null;

/** Set only after Auth /me has verified the current token. */
export function setVerifiedUserId(userId: string | null): void {
  verifiedUserId = userId;
}

export function privateStorageKey(key: string): string {
  if (!verifiedUserId) throw new Error('Private storage requires a verified user');
  return `knote_user_${verifiedUserId}_${key}`;
}
