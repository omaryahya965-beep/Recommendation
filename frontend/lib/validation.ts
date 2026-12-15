/**
 * The one validation helper for forms (QA round 3, group D).
 *
 * Every check returns a message in the UI language or null, so a form shows
 * it inline next to the field, as soon as the value is wrong, and drops it
 * as soon as the value is fixed. Values are never coerced: what the user
 * typed stays in the field ("-5" stays "-5" with an error, never "05").
 *
 * `installValidityMessages()` replaces the browser's native validation
 * bubbles (always in the browser's language) with translated text, for every
 * form at once (D5).
 */
import { currentT } from "./i18n/messages";

const fill = (template: string, params: Record<string, string | number>) =>
  template.replace(/\{(\w+)\}/g, (_, key: string) => String(params[key] ?? ""));

/** A whole number within [min, max], from the raw text of an input. */
export function integerInRange(
  raw: string,
  min: number,
  max: number,
  field?: string
): { value: number | null; error: string | null } {
  const T = currentT();
  const text = raw.trim();
  if (!text) return { value: null, error: field ? fill(T.validation.requiredField, { field }) : T.validation.required };
  if (!/^[-+]?\d+$/.test(text)) return { value: null, error: fill(T.validation.wholeNumber, { min, max }) };
  const value = Number(text);
  if (value < min || value > max) return { value: null, error: fill(T.validation.range, { min, max }) };
  return { value, error: null };
}

/** Required free text: whitespace alone is empty. Names the field (D6). */
export function requiredText(value: string, field: string): string | null {
  return value.trim() ? null : fill(currentT().validation.requiredField, { field });
}

/** At most `max` characters, with the current count (D23). */
export function maxLength(value: string, max: number, field?: string): string | null {
  if (value.length <= max) return null;
  const T = currentT();
  return fill(field ? T.validation.tooLongField : T.validation.tooLong, { field: field ?? "", max, count: value.length });
}

/** A file chosen for upload: never empty (D7). */
export function fileProblem(file: File | null | undefined): string | null {
  if (!file) return null;
  return file.size === 0 ? fill(currentT().validation.emptyFile, { name: file.name }) : null;
}

/** Two values that must match, e.g. a password and its confirmation (D16). */
export function mismatch(value: string, confirmation: string): string | null {
  if (!confirmation) return null;
  return value === confirmation ? null : currentT().validation.mismatch;
}

/** The translated message for a field's native validity state (D5). */
export function validityMessage(el: HTMLInputElement | HTMLTextAreaElement | HTMLSelectElement): string {
  const T = currentT();
  const state = el.validity;
  const input = el as HTMLInputElement;
  if (state.valueMissing) {
    if (input.type === "file") return T.validation.fileRequired;
    if (input.type === "checkbox" || input.type === "radio") return T.validation.choose;
    return T.validation.required;
  }
  if (state.typeMismatch) return input.type === "email" ? T.validation.email : T.validation.format;
  if (state.badInput) return input.type === "date" ? T.validation.date : T.validation.format;
  if (state.rangeUnderflow) {
    return input.type === "date" ? fill(T.validation.dateMin, { min: input.min }) : fill(T.validation.min, { min: input.min });
  }
  if (state.rangeOverflow) {
    return input.type === "date" ? fill(T.validation.dateMax, { max: input.max }) : fill(T.validation.max, { max: input.max });
  }
  if (state.stepMismatch) return T.validation.step;
  if (state.tooLong) return fill(T.validation.tooLong, { max: input.maxLength, count: input.value.length });
  if (state.tooShort) return fill(T.validation.tooShort, { min: input.minLength });
  if (state.patternMismatch) return input.title || T.validation.format;
  return T.validation.format;
}

type Field = HTMLInputElement | HTMLTextAreaElement | HTMLSelectElement;

const isField = (target: EventTarget | null): target is Field =>
  target instanceof HTMLInputElement || target instanceof HTMLTextAreaElement || target instanceof HTMLSelectElement;

/** Once, app-wide: native bubbles in the UI language. Returns the cleanup. */
export function installValidityMessages(): () => void {
  const onInvalid = (event: Event) => {
    if (!isField(event.target)) return;
    const el = event.target;
    // Only our own message: a component's setCustomValidity text is kept.
    if (el.validity.customError && el.dataset.validityAuto !== "1") return;
    el.setCustomValidity("");
    // `validity.valid`, not checkValidity(): that would fire "invalid" again.
    if (el.validity.valid) return;
    el.dataset.validityAuto = "1";
    el.setCustomValidity(validityMessage(el));
  };
  const onInput = (event: Event) => {
    if (!isField(event.target) || event.target.dataset.validityAuto !== "1") return;
    event.target.setCustomValidity("");
    delete event.target.dataset.validityAuto;
  };
  document.addEventListener("invalid", onInvalid, true);
  document.addEventListener("input", onInput, true);
  document.addEventListener("change", onInput, true);
  return () => {
    document.removeEventListener("invalid", onInvalid, true);
    document.removeEventListener("input", onInput, true);
    document.removeEventListener("change", onInput, true);
  };
}
