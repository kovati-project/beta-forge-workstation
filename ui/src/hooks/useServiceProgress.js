import { useSyncExternalStore } from 'react';
import { serviceProgress, subscribeServiceProgress } from '../utils/serviceActions';

// What a start of `name` in flight last said it is waiting for, or null.
export function useServiceProgress(name) {
  return useSyncExternalStore(subscribeServiceProgress, () => serviceProgress(name));
}
