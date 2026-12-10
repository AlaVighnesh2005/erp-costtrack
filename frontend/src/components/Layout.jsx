import { useEffect, useState } from "react";
import { NavLink, useLocation } from "react-router-dom";
import { UserButton } from "@clerk/react";
import {
  LayoutDashboard, CalendarDays, UserCheck, Truck, Boxes, CheckSquare, CreditCard, SlidersHorizontal,
  FileSpreadsheet, Database, ShieldCheck, Menu, Layers, PanelLeftClose, PanelLeftOpen, LogOut,
} from "lucide-react";
import { useApp } from "@/context/AppContext";
import { MyWorkButton } from "@/components/MyWork";
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle, SheetTrigger } from "@/components/ui/sheet";
import { ROLE_LABEL, useApi, signOutOracle } from "@/lib/api";

const NAV = [
  ["Workspace", [
    ["dashboard", "/", "Dashboard", LayoutDashboard],
    ["master", "/master", "Master Data", Layers],
    ["planning", "/planning", "Planning", CalendarDays],
  ]],
  ["Field entry", [
    ["labor", "/labor", "Labor Entry", UserCheck],
    ["equipment", "/equipment", "Equipment Entry", Truck],
    ["material", "/material", "Material Entry", Boxes],
  ]],
  ["Review", [
    ["approvals", "/approvals", "Approvals", CheckSquare],
    ["reports", "/reports", "Reports", FileSpreadsheet],
  ]],
  ["Administration", [
    ["rates", "/rate-cards", "Rate Cards", CreditCard],
    ["setup", "/setup", "Setup", SlidersHorizontal],
    ["erp", "/erp", "ERP Integration", Database],
    ["users", "/users", "Users & Roles", ShieldCheck],
  ]],
];

const SIDEBAR_PREFERENCE = "cb_sidebar_collapsed";

function pageLink(pathname) {
  return NAV.flatMap(([, links]) => links).find(([, path]) =>
    pathname === path || (path !== "/" && pathname.startsWith(`${path}/`)));
}

export const pageLabel = (pathname) => pathname.replace(/\/$/, "") === "/my-work" ? "My work" : pageLink(pathname)?.[2] || "Workspace";
export const pagePermission = (pathname) => pageLink(pathname)?.[0];

const Sidebar = ({ mobile = false, onNav }) => {
  const { can } = useApp();
  const groups = NAV.map(([name, links]) => [name, links.filter(([key]) => can(key))]);
  return (
    <nav className="cb-nav" aria-label="Main navigation">
      {groups.filter(([, links]) => links.length > 0).map(([name, links]) => (
        <div className="cb-nav-group" key={name}>
          <p className="cb-nav-heading">{name}</p>
          {links.map(([key, to, label, Icon]) => (
            <NavLink key={key} to={to} end={to === "/"} onClick={onNav} title={label}
              className="cb-nav-link" data-testid={`${mobile ? "mobile" : "sidebar"}-nav-${key}`}>
              <Icon className="h-[18px] w-[18px] shrink-0" strokeWidth={1.8} aria-hidden="true" />
              <span className="cb-nav-label">{label}</span>
            </NavLink>
          ))}
        </div>
      ))}
    </nav>
  );
};

const ErpPill = () => {
  const api = useApi();
  const [st, setSt] = useState(null);
  useEffect(() => {
    api.get("/erp/status", { params: { summary: true } }).then((r) => setSt(r.data)).catch(() => {});
  }, [api]);
  if (!st) return null;
  return (
    <span data-testid="erp-status-pill" className="cb-connection-pill hidden xl:inline-flex">
      <span className={`h-1.5 w-1.5 rounded-full ${st.connected ? "bg-emerald-300" : "bg-white/50"}`} aria-hidden="true" />
      {st.connected ? "Oracle Fusion PPM connected" : "Oracle not connected - sample data"}
    </span>
  );
};

export default function Layout({ children }) {
  const { me } = useApp();
  const api = useApi();
  const [open, setOpen] = useState(false);
  const [collapsed, setCollapsed] = useState(() => {
    try { return localStorage.getItem(SIDEBAR_PREFERENCE) === "true"; } catch { return false; }
  });
  const loc = useLocation();
  useEffect(() => { setOpen(false); }, [loc.pathname]);
  useEffect(() => {
    const desktop = window.matchMedia("(min-width: 1024px)");
    const closeOnDesktop = (event) => { if (event.matches) setOpen(false); };
    desktop.addEventListener("change", closeOnDesktop);
    return () => desktop.removeEventListener("change", closeOnDesktop);
  }, []);
  const toggleSidebar = () => {
    const next = !collapsed;
    setCollapsed(next);
    try { localStorage.setItem(SIDEBAR_PREFERENCE, String(next)); } catch {}
  };
  const sidebarLabel = collapsed ? "Expand sidebar" : "Collapse sidebar";
  return (
    <div className="cb-shell min-h-screen bg-background" data-sidebar={collapsed ? "compact" : "expanded"}>
      <a className="sr-only focus:not-sr-only focus:fixed focus:left-3 focus:top-2 focus:z-50 focus:rounded-md focus:bg-card focus:px-4 focus:py-2 focus:text-foreground"
        href="#cb-main">Skip to content</a>
      <header className="cb-topbar fixed inset-x-0 top-0 z-30 flex items-center justify-between gap-2 px-3 sm:gap-4 sm:px-5">
        <div className="flex min-w-0 items-center gap-2 sm:gap-3">
          <button type="button" className="cb-menu-button hidden lg:inline-flex" onClick={toggleSidebar}
            aria-label={sidebarLabel} title={sidebarLabel} aria-expanded={!collapsed} aria-controls="cb-desktop-nav" data-testid="desktop-menu-btn">
            {collapsed ? <PanelLeftOpen className="h-5 w-5" aria-hidden="true" /> : <PanelLeftClose className="h-5 w-5" aria-hidden="true" />}
          </button>
          <Sheet open={open} onOpenChange={setOpen}>
            <SheetTrigger asChild>
              <button type="button" className="cb-menu-button inline-flex lg:hidden" aria-label="Open navigation" data-testid="mobile-menu-btn">
                <Menu className="h-5 w-5" aria-hidden="true" />
              </button>
            </SheetTrigger>
            <SheetContent side="left" className="flex w-[min(20rem,calc(100vw-2rem))] flex-col gap-0 bg-card p-0">
              <SheetHeader className="flex-row items-center gap-2.5 space-y-0 border-b py-3.5 pl-4 pr-11 text-left">
                <span className="cb-brand-mark" aria-hidden="true">CB</span>
                <div className="min-w-0">
                  <SheetTitle>CostBridge</SheetTitle>
                  <p className="truncate text-xs text-muted-foreground" title={me?.name || me?.email}>
                    {me?.name || me?.email} · {ROLE_LABEL[me?.role]}
                  </p>
                </div>
                <SheetDescription className="sr-only">Choose a page in CostBridge.</SheetDescription>
              </SheetHeader>
              <div className="min-h-0 flex-1 overflow-y-auto overscroll-contain">
                <Sidebar mobile onNav={() => setOpen(false)} />
              </div>
            </SheetContent>
          </Sheet>
          <div className="flex min-w-0 items-center gap-2.5">
            <span className="cb-brand-mark" aria-hidden="true">CB</span>
            <span className="truncate text-lg font-bold tracking-tight sm:text-xl">CostBridge</span>
            <span className="hidden shrink-0 text-xs text-white/75 md:inline">by Edvenswa</span>
          </div>
        </div>
        <div className="flex min-w-0 items-center gap-2 sm:gap-3">
          <MyWorkButton />
          <ErpPill />
          <div className="hidden min-w-0 border-l border-white/20 pl-3 leading-tight sm:block">
            <div data-testid="topbar-user-name" className="max-w-40 truncate text-sm font-semibold" title={me?.name || me?.email}>{me?.name || me?.email}</div>
            <div data-testid="topbar-user-role" className="text-xs text-white/75">{ROLE_LABEL[me?.role]}</div>
          </div>
          {me?.auth === "oracle" ? (
            <button
              type="button"
              onClick={() => signOutOracle(api)}
              title="Sign out of Oracle Fusion session"
              aria-label="Sign out"
              className="cb-header-action inline-flex h-9 shrink-0 items-center gap-1.5 whitespace-nowrap rounded-md px-2.5 text-sm transition-colors"
            >
              <LogOut className="h-4 w-4" aria-hidden="true" />
              <span className="hidden sm:inline">Sign out</span>
            </button>
          ) : (
            <UserButton />
          )}
        </div>
      </header>
      <aside id="cb-desktop-nav" className="cb-sidebar">
        <Sidebar />
      </aside>
      <main id="cb-main" tabIndex={-1} className="cb-main">
        <div className="cb-content">{children}</div>
      </main>
    </div>
  );
}
