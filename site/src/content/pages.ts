/** The pages of the site. The addresses, search tags, share images, structured data and sitemap of every language follow this list. */

export const PAGES = ["home", "architecture"] as const;

export type PageId = (typeof PAGES)[number];

/** A page that is still being written stays out: its address answers 404 and no tag or sitemap names it. */
export const PUBLISHED: readonly PageId[] = ["home", "architecture"];
