import type { LibraryTemplate } from "@/api/client";
import { Badge } from "@/components/ui/badge";

/** Default, auto-classify, archived and replaced markers of a template in the library and builder. */
export function TemplateBadges({ template }: { template: LibraryTemplate }) {
  const badges: [string, string][] = [];
  if (template.is_org_default) {
    badges.push(["Default", "Uploads that name no template use it."]);
  }
  if (template.classify_candidate) {
    badges.push(["Auto-classify", "Automatic classification may pick it."]);
  }
  if (template.archived) {
    badges.push(["Archived", "Read-only; uploads can't use it until it is restored."]);
  }
  if (template.replaces_built_in) {
    badges.push([
      "Replaces built-in",
      "Uploads naming this key use this template, not the built-in.",
    ]);
  }
  if (template.replaced) {
    badges.push(["Replaced", "Your organization's template with this key is used instead."]);
  }
  if (template.has_draft && template.version !== null) {
    badges.push(["Unpublished changes", "A draft is waiting to be published."]);
  }
  if (badges.length === 0) {
    return null;
  }
  return (
    <div className="flex flex-wrap gap-1">
      {badges.map(([label, title]) => (
        <Badge key={label} variant={label === "Default" ? "default" : "outline"} title={title}>
          {label}
        </Badge>
      ))}
    </div>
  );
}
