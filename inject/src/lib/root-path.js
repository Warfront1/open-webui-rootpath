import { base } from '$app/paths';

// Upstream compares route paths without the deployment base. Normalize only
// same-origin URLs so external links keep the path they were given.
export function stripBase(url) {
	if (!url) return url;
	const path = url.pathname;
	if (typeof window !== 'undefined' && url.origin !== window.location.origin) return path;
	if (!base) return path;
	if (path === base) return '/';
	return path.startsWith(`${base}/`) ? path.slice(base.length) : path;
}

export function withBase(path) {
	if (!path || !base) return path;
	if (path === base || path.startsWith(`${base}/`)) return path;
	return path.startsWith('/') ? `${base}${path}` : path;
}