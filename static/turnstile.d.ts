export interface TurnstileCheck {
  getToken(): string | null;
  reset(): void;
  remove(): void;
}
export function setupTurnstile(container: HTMLElement, siteKey: string | null, action: string): Promise<TurnstileCheck | null>;
