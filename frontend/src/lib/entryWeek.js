export const calendarDate = (day) => {
  const [year, month, date] = day.split("-").map(Number);
  const local = new Date(0);
  local.setHours(12, 0, 0, 0);
  local.setFullYear(year, month - 1, date);
  return local;
};

export const dateKey = (date) => {
  const pad = (value) => String(value).padStart(2, "0");
  return `${String(date.getFullYear()).padStart(4, "0")}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}`;
};

export function mondayFor(day) {
  const date = calendarDate(day);
  date.setDate(date.getDate() - ((date.getDay() + 6) % 7));
  return dateKey(date);
}

export function daysInWeek(monday) {
  return Array.from({ length: 7 }, (_, offset) => {
    const date = calendarDate(monday);
    date.setDate(date.getDate() + offset);
    return dateKey(date);
  });
}

export function datesInRange(start, end) {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(start) || !/^\d{4}-\d{2}-\d{2}$/.test(end) || start > end) return [];
  const day = calendarDate(start);
  const last = calendarDate(end);
  const dates = [];
  while (day <= last) {
    dates.push(dateKey(day));
    day.setDate(day.getDate() + 1);
  }
  return dates;
}

export function entryId() {
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  bytes[6] = (bytes[6] & 0x0f) | 0x40;
  bytes[8] = (bytes[8] & 0x3f) | 0x80;
  const hex = Array.from(bytes, (byte) => byte.toString(16).padStart(2, "0")).join("");
  return [hex.slice(0, 8), hex.slice(8, 12), hex.slice(12, 16), hex.slice(16, 20), hex.slice(20)].join("-");
}

export function usageRows(lines, bonuses = []) {
  const byResource = new Map();
  for (const line of lines) {
    const row = byResource.get(line.resource_number) || {
      resource_number: line.resource_number, hours: {}, planned: {}, present: line.present !== false,
    };
    row.hours[line.hour_type] = line.present === false ? null : line.hours;
    if (line.planned_hours != null) row.planned[line.hour_type] = line.planned_hours;
    if (line.reason_code) row.reason_code = line.reason_code;
    byResource.set(line.resource_number, row);
  }
  for (const bonus of bonuses) {
    const row = byResource.get(bonus.resource_number);
    if (row) Object.assign(row, { bonus_type: bonus.bonus_type, bonus_amount: bonus.amount });
  }
  return Array.from(byResource.values());
}

export function dayFields(type, rows, hourTypes) {
  if (type === "material") {
    return {
      lines: rows.filter((row) => [row.qty_issued, row.qty_wasted, row.qty_returned].some((value) => value != null))
        .map(({ item_number, qty_issued, qty_wasted, qty_returned, reason_code, warehouse }) => ({
          item_number, qty_issued, qty_wasted, qty_returned, reason_code, warehouse,
        })),
      bonuses: [],
    };
  }
  return {
    lines: rows.flatMap((row) => hourTypes.filter(({ code }) => Number(row.hours[code]) !== 0 && row.hours[code] != null || row.planned[code] != null)
      .map(({ code, requires_reason }) => ({
        resource_number: row.resource_number, hour_type: code,
        hours: row.present ? Number(row.hours[code] || 0) : 0, present: row.present,
        plan_line: row.planned[code] != null, planned_hours: row.planned[code],
        reason_code: requires_reason && row.reason_code ? row.reason_code : undefined,
      }))),
    bonuses: type === "labor" ? rows.filter((row) => row.present && row.resource_number && row.bonus_type && Number(row.bonus_amount) > 0)
      .map((row) => ({ resource_number: row.resource_number, bonus_type: row.bonus_type, amount: Number(row.bonus_amount) })) : [],
  };
}

export function materialPlanRows(lines) {
  return lines.map((line) => ({
    item_number: line.item_number, planned_qty: line.planned_qty, used_qty: line.used_qty,
    qty_issued: null, qty_wasted: null, qty_returned: null,
  }));
}
