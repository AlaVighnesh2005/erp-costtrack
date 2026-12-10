import { useMemo, useState } from "react";
import { Check, ChevronDown } from "lucide-react";
import { Command, CommandInput, CommandItem, CommandList } from "@/components/ui/command";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";

const VISIBLE_LIMIT = 100;

function searchOptions(options, input) {
  const query = input.trim().toLowerCase();
  if (!query) return options;
  const exact = [], prefixes = [], partial = [];
  for (const option of options) {
    const value = String(option.value).toLowerCase();
    const extra = String(option.searchText ?? "").toLowerCase();
    const text = `${option.label.toLowerCase()} ${extra}`;
    if (value === query || extra.split(/\s+/).includes(query)) {
      exact.push(option);
    } else if (value.startsWith(query) || text.split(/\s+/).some((word) => word.startsWith(query))) {
      prefixes.push(option);
    } else if (text.includes(query) || value.includes(query)) {
      partial.push(option);
    }
  }
  return [...exact, ...prefixes, ...partial];
}

export default function SearchablePicker({
  options, value, onChange, testid, ariaLabel, placeholder = "Select an option",
  searchPlaceholder = "Search by name or ID", disabled = false, emptyText = "No options available.", onSearch, searchStatus,
  multiple = false, selectedCountLabel = (count) => `${count} selected`,
}) {
  const [open, setOpen] = useState(false);
  const [input, setInput] = useState("");
  const [visibleCount, setVisibleCount] = useState(VISIBLE_LIMIT);
  const matches = useMemo(() => searchOptions(options, input), [options, input]);
  const selected = multiple ? null : options.find((option) => String(option.value) === String(value));
  const chosen = multiple ? value : [];
  const display = multiple && chosen.length ? selectedCountLabel(chosen.length) : selected?.label;
  const search = (next) => {
    setInput(next);
    setVisibleCount(VISIBLE_LIMIT);
    onSearch?.(next);
  };
  const toggle = (next) => {
    // Reset the results when opening so dismissal never expands the list.
    if (next) search("");
    else onSearch?.("");
    setOpen(next);
  };
  const select = (option) => {
    if (multiple) {
      onChange(chosen.includes(option.value) ? chosen.filter((item) => item !== option.value) : [...chosen, option.value]);
      return;
    }
    toggle(false);
    if (String(option.value) !== String(value)) onChange(option.value);
  };
  return (
    <Popover open={open && !disabled} onOpenChange={toggle}>
      <PopoverTrigger asChild>
        <button type="button" className="cb-input flex w-full min-w-0 items-center justify-between gap-2 text-left"
          disabled={disabled} aria-label={ariaLabel} data-testid={testid}>
          <span className={display ? "truncate" : "truncate text-muted-foreground"} title={display}>
            {display || (!multiple && value && !disabled ? `${value} - unavailable` : placeholder)}
          </span>
          <ChevronDown className="h-4 w-4 shrink-0 text-muted-foreground" aria-hidden="true" />
        </button>
      </PopoverTrigger>
      {/* Unmount on close so a quick reopen cannot resize the outgoing popover. */}
      <PopoverContent align="start" aria-label={placeholder} className="w-[min(28rem,var(--radix-popover-content-available-width))] min-w-[min(var(--radix-popover-trigger-width),var(--radix-popover-content-available-width))] overflow-hidden p-0 data-[state=closed]:hidden">
        <Command shouldFilter={false} label={searchPlaceholder}>
          <CommandInput placeholder={searchPlaceholder} value={input} onValueChange={search}
            data-testid={testid ? `${testid}-search` : undefined} />
          <CommandList className="max-h-[min(18rem,calc(var(--radix-popover-content-available-height)_-_5rem))] p-1">
            {matches.slice(0, visibleCount).map((option) => (
              <CommandItem key={option.value} value={String(option.value)} disabled={option.disabled}
                onSelect={() => select(option)}>
                <Check className={(multiple ? chosen.includes(option.value) : String(option.value) === String(value))
                  ? "opacity-100" : "opacity-0"} aria-hidden="true" />
                <span className="min-w-0 break-words py-0.5">{option.label}</span>
                {multiple && chosen.includes(option.value) && <span className="sr-only">Selected</span>}
              </CommandItem>
            ))}
          </CommandList>
          {!matches.length && (
            <p role="status" className="px-4 pb-4 pt-1 text-sm text-muted-foreground">
              {searchStatus || (options.length ? "No matches. Try a different name or ID." : emptyText)}
            </p>
          )}
        </Command>
        {matches.length > visibleCount && (
          <div className="flex items-center justify-between gap-2 border-t px-3 py-2 text-xs">
            <span className="text-muted-foreground">{visibleCount} of {matches.length.toLocaleString()} results</span>
            <button type="button" className="rounded px-2 py-1 text-foreground hover:bg-accent"
              onClick={() => setVisibleCount((current) => current + VISIBLE_LIMIT)}>Show more</button>
          </div>
        )}
      </PopoverContent>
    </Popover>
  );
}
