import { useEffect } from "react";
import { useLocation } from "react-router-dom";
import { rememberEntrySource } from "../lib/entrySource";
import { trackPageView } from "../lib/analytics";

export function RouteChangeTracker() {
  const location = useLocation();

  useEffect(() => {
    if (location.pathname === "/login" || location.pathname === "/register") {
      rememberEntrySource(location.search);
    }
    trackPageView();
  }, [location.pathname, location.search, location.hash]);

  return null;
}
