import { createRoot, hydrateRoot } from "react-dom/client";
import { PAGES } from "./content/pages.ts";
import "./styles.css";
import { treeOf } from "./tree.tsx";

const root = document.getElementById("root");
if (!root) throw new Error("index.html has no #root element");

const page = PAGES.find((id) => id === document.documentElement.dataset.page) ?? "home";
const tree = await treeOf(document.documentElement.lang, page);
// The development server sends an empty root; the build sends a rendered one.
if (root.firstElementChild) hydrateRoot(root, tree);
else createRoot(root).render(tree);
