// A few 16 px line icons for the viewer toolbars, drawn inline: no icon library for four shapes.

import type { ReactNode } from 'react';

function Icon({ children }: { children: ReactNode }) {
  return (
    <svg width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      {children}
    </svg>
  );
}

export const HomeIcon = () => (
  <Icon>
    <path d="M2.5 7.5 8 3l5.5 4.5" />
    <path d="M4 6.5V13h3V9.5h2V13h3V6.5" />
  </Icon>
);

export const PlusIcon = () => (
  <Icon>
    <path d="M8 3.5v9M3.5 8h9" />
  </Icon>
);

export const MinusIcon = () => (
  <Icon>
    <path d="M3.5 8h9" />
  </Icon>
);

/** A box with a plane through it. */
export const SectionIcon = () => (
  <Icon>
    <path d="M3 5.5 8 3l5 2.5v5L8 13l-5-2.5z" />
    <path d="M1.5 9.5 8 6.5l6.5 3" strokeDasharray="1.5 1.5" />
  </Icon>
);
