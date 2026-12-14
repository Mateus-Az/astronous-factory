/** The page of a wrong address: static, without the script of the simulation. */
import type { Route } from "./routes.ts";
import { escapeHtml, SITE_NAME, type PageText } from "./site.ts";

export const notFoundHeadOf = ({ notFound }: PageText): string[] => [
  `<title>${escapeHtml(`${notFound.title} | ${SITE_NAME}`)}</title>`,
  '<meta name="robots" content="noindex" />',
];

/** `home` is the home page of the language of the wrong address; `homes` has the one of every language. */
export function notFoundMarkupOf(home: Route, homes: readonly Route[]): string {
  const { notFound } = home.text;
  const linkTo = ({ path, language }: Route): string =>
    `<li><a href="${path}" lang="${language.code}" hreflang="${language.code}" class="underline underline-offset-4">${escapeHtml(language.name)}</a></li>`;
  return [
    '<main class="mx-auto flex min-h-svh max-w-[40rem] flex-col items-start justify-center gap-6 px-5 py-16">',
    `<img src="/favicon.svg" alt="${SITE_NAME}" width="48" height="48" />`,
    `<h1 class="font-display text-4xl">${escapeHtml(notFound.title)}</h1>`,
    `<p>${escapeHtml(notFound.text)}</p>`,
    `<p><a href="${home.path}" class="underline underline-offset-4">${escapeHtml(notFound.home)}</a></p>`,
    `<ul class="flex flex-wrap gap-x-6 gap-y-3 text-sm">${homes.filter((other) => other !== home).map(linkTo).join("")}</ul>`,
    "</main>",
  ].join("");
}
