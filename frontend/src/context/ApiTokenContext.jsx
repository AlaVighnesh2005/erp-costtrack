import { createContext } from "react";

// Oracle sessions use the API client's cookie transport. Clerk's
// token supplier is installed only while its provider is actually needed.
export const ApiTokenContext = createContext(async () => null);
