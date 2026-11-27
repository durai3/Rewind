// Agent identity colours. A team's cards take the validated categorical slots
// in card order and keep them on every screen and topology: colour follows the
// agent, never its rank or position. Six slots are the adjacent-pair-validated
// prefix of the reference palette; identity is never colour alone (every node
// and row also carries the codename).

export const SERIES_SLOTS = 8;

/** CSS custom property for an agent's colour (defined per theme in tokens.css). */
export function agentColorVar(index: number): string {
  const slot = (((index % SERIES_SLOTS) + SERIES_SLOTS) % SERIES_SLOTS) + 1;
  return `var(--series-${slot})`;
}

export function colorMap(agentIds: readonly string[]): Record<string, string> {
  return Object.fromEntries(agentIds.map((id, i) => [id, agentColorVar(i)]));
}
