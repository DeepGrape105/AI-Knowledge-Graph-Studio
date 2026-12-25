/** Keep non-text elements such as images and attachments; discard only empty formatting. */
export function isSemanticallyEmptyNote(content: string | null | undefined): boolean {
  if (content == null) return true;
  if (/<[^>]*(?:data-type|data-attachment|data-file|data-blob|contenteditable\s*=\s*['"]?false|class\s*=\s*['"][^'"]*(?:attachment|image|file))/i.test(content)) {
    return false;
  }
  const text = content
    .replace(/<\/?(?:p|div|span|br|strong|em|b|i|u|s|strike|mark|font|h[1-6]|blockquote|ul|ol|li)(?:\s+[^>]*)?\/?>/gi, '')
    .replace(/&#(?:x([0-9a-f]+)|([0-9]+));/gi, (_match, hex: string, decimal: string) =>
      String.fromCodePoint(parseInt(hex || decimal, hex ? 16 : 10)))
    .replace(/&(?:nbsp|ensp|emsp|thinsp|zwnj|zwj|ZeroWidthSpace);/gi, ' ');
  return text.replace(/[\s\u00a0\u2000-\u200d\u2028\u2029\u202f\u205f\u3000\ufeff]/gu, '') === '';
}

export function normalizeNoteContent(content: string): string {
  return isSemanticallyEmptyNote(content) ? '' : content;
}
