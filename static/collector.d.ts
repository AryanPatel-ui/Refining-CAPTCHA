export interface BrowserMeasurements {
  mouse_movement_count: number;
  avg_mouse_speed: number | null;
  mouse_direction_changes: number;
  click_count: number;
  avg_click_interval: number | null;
  avg_key_interval_ms: number | null;
  scroll_count: number;
}

export function startObservation(target?: Document): {
  snapshot(): BrowserMeasurements;
  stop(): void;
};
