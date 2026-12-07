const API_TOKEN_STORAGE_KEY = 'refdata_api_token';

export function getApiToken(): string | null {
  if (typeof window === 'undefined') {
    return null;
  }
  return window.localStorage.getItem(API_TOKEN_STORAGE_KEY);
}

export function setApiToken(token: string | null): void {
  if (typeof window === 'undefined') {
    return;
  }
  if (token) {
    window.localStorage.setItem(API_TOKEN_STORAGE_KEY, token);
  } else {
    window.localStorage.removeItem(API_TOKEN_STORAGE_KEY);
  }
}
