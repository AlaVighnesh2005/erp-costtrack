export function bonusTypeNames(lookups = [], rates = []) {
  const statuses = new Map();
  const names = new Set();
  for (const lookup of lookups) {
    if (lookup.type !== "BONUS_TYPE" || !lookup.meaning) continue;
    const key = lookup.meaning.toLowerCase();
    const active = lookup.status !== "Inactive";
    statuses.set(key, active || statuses.get(key) === true);
    if (active) names.add(lookup.meaning);
  }
  // Older CostBridge versions could save a rate without creating a lookup.
  for (const { bonus_type: name } of rates) {
    if (name && statuses.get(name.toLowerCase()) !== false) names.add(name);
  }
  return [...names];
}

export function bonusRatesForDate(lookups, rates, date) {
  const allowed = new Set(bonusTypeNames(lookups, rates));
  const effective = new Map();
  for (const rate of rates || []) {
    if (!allowed.has(rate.bonus_type) || (rate.effective_from && rate.effective_from > date)
      || (rate.effective_to && rate.effective_to < date)) continue;
    effective.set(rate.bonus_type, effective.has(rate.bonus_type) ? null : rate);
  }
  return [...effective.values()].filter(Boolean);
}
