// The React context object behind AppProvider and useApp. It lives in its own
// module so AppContext.jsx exports only a component (react-refresh, #288).
import { createContext } from 'react';

export const AppContext = createContext();
