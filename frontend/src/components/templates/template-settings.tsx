import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import {
  MAX_DESCRIPTION,
  MAX_INSTRUCTIONS,
  REVIEW_TRIGGERS,
  type ReviewTrigger,
  type Definition,
} from "@/lib/template-builder";

function Counter({ length, max }: { length: number; max: number }) {
  return (
    <span className={length > max ? "text-destructive" : undefined}>
      {length} / {max}
    </span>
  );
}

/** Name, document type, the classifier's description, the model's instructions and the review policy. */
export function TemplateSettings({
  definition,
  onChange,
  readOnly,
}: {
  definition: Definition;
  onChange: (definition: Definition) => void;
  readOnly: boolean;
}) {
  const triggers = definition.review_policy.require_review_on;
  const description = definition.description ?? "";
  const instructions = definition.instructions ?? "";
  return (
    <div className="flex max-w-2xl flex-col gap-5">
      <div className="grid gap-4 sm:grid-cols-2">
        <div className="flex flex-col gap-1.5">
          <Label htmlFor="definition-name">Name</Label>
          <Input
            id="definition-name"
            value={definition.name}
            maxLength={200}
            disabled={readOnly}
            onChange={(event) => {
              onChange({ ...definition, name: event.target.value });
            }}
          />
        </div>
        <div className="flex flex-col gap-1.5">
          <Label htmlFor="definition-type">Document type</Label>
          <Input
            id="definition-type"
            value={definition.document_type}
            maxLength={64}
            disabled={readOnly}
            className="font-mono"
            onChange={(event) => {
              onChange({ ...definition, document_type: event.target.value });
            }}
          />
          <p className="text-xs text-muted-foreground">
            Reported as <code>document.type</code> in results, e.g. <code>invoice</code>.
          </p>
        </div>
      </div>
      <div className="flex flex-col gap-1.5">
        <Label htmlFor="definition-description">Description</Label>
        <Textarea
          id="definition-description"
          value={description}
          rows={3}
          disabled={readOnly}
          aria-describedby="definition-description-help"
          onChange={(event) => {
            onChange({ ...definition, description: event.target.value || null });
          }}
        />
        <p
          id="definition-description-help"
          className="flex justify-between gap-2 text-xs text-muted-foreground"
        >
          <span>
            Which documents this template is for. Automatic classification reads it to tell your
            templates apart (for example “A purchase order from a buyer, not an invoice”).
          </span>
          <Counter length={description.length} max={MAX_DESCRIPTION} />
        </p>
      </div>
      <div className="flex flex-col gap-1.5">
        <Label htmlFor="definition-instructions">Instructions for the model</Label>
        <Textarea
          id="definition-instructions"
          value={instructions}
          rows={5}
          disabled={readOnly}
          aria-describedby="definition-instructions-help"
          onChange={(event) => {
            onChange({ ...definition, instructions: event.target.value || null });
          }}
        />
        <p
          id="definition-instructions-help"
          className="flex justify-between gap-2 text-xs text-muted-foreground"
        >
          <span>
            How to read these documents, e.g. “Amounts are tax-exclusive unless marked incl. VAT”.
            They can't override the system rules (copy values as printed, null when absent).
          </span>
          <Counter length={instructions.length} max={MAX_INSTRUCTIONS} />
        </p>
      </div>
      <fieldset className="flex flex-col gap-2">
        <legend className="mb-1 text-sm font-medium">Send a document to review when</legend>
        {REVIEW_TRIGGERS.map((trigger) => (
          <label key={trigger.value} className="flex items-center gap-2 text-sm">
            <input
              type="checkbox"
              checked={triggers.includes(trigger.value)}
              disabled={readOnly}
              onChange={(event) => {
                const next: ReviewTrigger[] = event.target.checked
                  ? [...triggers, trigger.value]
                  : triggers.filter((item) => item !== trigger.value);
                onChange({ ...definition, review_policy: { require_review_on: next } });
              }}
            />
            {trigger.label}
          </label>
        ))}
        <p className="text-xs text-muted-foreground">
          The organization's review setting (Settings → Processing) can still send every document to
          review, or none.
        </p>
      </fieldset>
    </div>
  );
}
