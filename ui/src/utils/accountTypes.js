// Authentik account types (#607), as loadout-manager/api/admin.py has them. The
// user table offers Delete only for a person's account (the API refuses service
// accounts and accounts whose type it does not know), and the overview does not
// count service accounts as users.
export const PERSON_TYPES = ['internal', 'external'];
export const SERVICE_TYPES = ['service_account', 'internal_service_account'];
