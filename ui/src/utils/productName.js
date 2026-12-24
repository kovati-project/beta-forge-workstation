// The product name shown in the UI: one place, overridable at build time with
// VITE_PRODUCT_NAME (#288). It was "Kovati OS" in some places, "Kovati" in the
// tab title and the env value in the sidebar.
export const PRODUCT_NAME = import.meta.env?.VITE_PRODUCT_NAME || 'Kovati OS';

/** Browser tab title for a page: "Settings · Kovati OS". */
export function documentTitle(pageName) {
  return pageName ? `${pageName} · ${PRODUCT_NAME}` : PRODUCT_NAME;
}
