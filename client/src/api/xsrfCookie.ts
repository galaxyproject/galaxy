/**
 * Galaxy sets no ``XSRF-TOKEN`` cookie, so axios has no token to copy into a
 * request header. Looking for one is not free, though: since axios 1.21 the
 * XHR adapter reads the cookie with the asynchronous Cookie Store API where
 * the browser has it, and only sends the request when that read returns, in a
 * later task. A request made right before the page goes away (a click, then a
 * page load or a closed tab) was then never sent.
 */
import axios, { type AxiosInstance } from "axios";

/**
 * Stop ``instance`` (the global axios by default) from looking for the XSRF
 * cookie, so it sends a request in the task that makes it. Call once at app boot.
 */
export function disableXsrfCookieLookup(instance: AxiosInstance = axios) {
    instance.defaults.withXSRFToken = false;
}
