export function webOrigin(value) {
  try {
    const url = new URL(value);
    if (['http:', 'https:'].includes(url.protocol) && !url.username && !url.password &&
        !url.hostname.includes('*')) return url.origin;
  } catch {
    // A malformed URL carries no permission.
  }
  return null;
}

export function permissionFor(origin) {
  // Chrome host permissions apply to every port. The exact origin is checked separately.
  const url = new URL(origin);
  return {origins: [url.protocol + '//' + url.hostname + '/*']};
}

export function permissionsFor(origins) {
  return {origins: [...new Set(origins.map(origin => permissionFor(origin).origins[0]))]};
}
