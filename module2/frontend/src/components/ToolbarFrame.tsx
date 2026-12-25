import type { CSSProperties, ReactNode } from 'react';

/** Shared toolbar surface; each workspace owns its own safe actions. */
export function ToolbarFrame({ children, style }: { children: ReactNode; style?: CSSProperties }) {
  return <div style={{
    position: 'absolute', top: 20, left: 20, right: 20, zIndex: 100,
    background: 'white', padding: '10px 16px', borderRadius: 12,
    border: '1px solid #e7e5e4', display: 'flex', gap: 8,
    alignItems: 'center', flexWrap: 'wrap', boxShadow: '0 4px 20px rgba(0,0,0,0.06)',
    ...style,
  }}>{children}</div>;
}
