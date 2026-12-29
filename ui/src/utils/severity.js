// Tag colour of an alert's severity label. One that is not known is gray: green
// would read as healthy.
export function severityVariant(severity) {
  switch (String(severity || '').trim().toLowerCase()) {
    case 'critical':
    case 'crit':
      return 'red';
    case 'warning':
    case 'warn':
      return 'amber';
    case 'info':
      return 'cyan';
    default:
      return 'gray';
  }
}
