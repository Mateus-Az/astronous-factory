import { GitHubMark } from "@/components/github-mark.tsx";
import { Button } from "@/components/ui/button.tsx";
import { fileUrl, STATUS, type RepositoryFile } from "@/content/status.ts";
import { useLocale } from "@/hooks/use-locale.ts";
import { cn } from "@/lib/utils";

const DOCUMENTS = ["architecture", "configuration", "modules", "contributing"] as const satisfies readonly RepositoryFile[];

const LINK = "underline decoration-line-strong underline-offset-4 transition-colors duration-200 hover:text-fg hover:decoration-current";

/** A text link to one file of the repository. */
export function FileLink({ file, className, children }: { file: RepositoryFile; className?: string; children: string }) {
  return <a href={fileUrl(file)} className={cn(LINK, className)}>{children} <span aria-hidden>↗</span></a>;
}

export function GitHubButton({ variant }: { variant?: "primary" | "secondary" }) {
  const { common } = useLocale();
  return <Button asChild size="lg" variant={variant}><a href={STATUS.repository}><GitHubMark />{common.viewOnGitHub}</a></Button>;
}

/** The documents of the repository worth reading next. */
export function DocumentLinks({ className }: { className?: string }) {
  const { docs } = useLocale();
  return (
    <nav aria-label={docs.title} className={className}>
      <ul className="flex flex-wrap gap-x-6 gap-y-2">
        {DOCUMENTS.map((file) => <li key={file}><FileLink file={file}>{docs[file]}</FileLink></li>)}
      </ul>
    </nav>
  );
}
