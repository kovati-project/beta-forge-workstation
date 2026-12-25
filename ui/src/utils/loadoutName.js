// Same rule as NAME_RE in loadout-manager/api/custom_loadouts.py, so a bad name
// is caught while typing instead of after Save (#288).
export const LOADOUT_NAME_RE = /^[a-z0-9][a-z0-9-]{1,46}[a-z0-9]$/;
export const LOADOUT_NAME_HINT =
  "3-48 characters: a-z, 0-9 and '-', starting and ending with a letter or digit.";

export function loadoutNameProblem(name) {
  if (!name) return null;            // nothing typed yet: Save is disabled anyway
  if (name.length < 3) return 'Name is too short (at least 3 characters).';
  if (name.length > 48) return 'Name is too long (at most 48 characters).';
  if (/[^a-z0-9-]/.test(name)) return "Name may only use a-z, 0-9 and '-'.";
  if (!LOADOUT_NAME_RE.test(name)) return "Name must start and end with a letter or digit.";
  return null;
}
