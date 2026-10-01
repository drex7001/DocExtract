import { ArrowDown, ArrowUp, Plus, Trash2 } from "lucide-react";
import { useState } from "react";

import type { FieldDef, ItemDef } from "@/api/client";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { NativeSelect } from "@/components/ui/select";
import { Textarea } from "@/components/ui/textarea";
import {
  addField,
  changeItemType,
  changeType,
  FIELD_TYPES,
  type FieldPath,
  type FieldType,
  MAX_DEPTH,
  MAX_DESCRIPTION,
  moveField,
  parseValues,
  removeField,
  updateField,
} from "@/lib/template-builder";
import { cn } from "@/lib/utils";

interface TreeProps {
  root: FieldDef[];
  onChange: (fields: FieldDef[]) => void;
  problems: Map<string, string[]>;
  readOnly: boolean;
}

/** Enum values, one per line; keeps what is being typed (blank lines) while the definition gets the list. */
function ValuesInput({
  values,
  label,
  readOnly,
  onChange,
}: {
  values: string[];
  label: string;
  readOnly: boolean;
  onChange: (values: string[]) => void;
}) {
  const [text, setText] = useState(values.join("\n"));
  const [seen, setSeen] = useState(values);
  if (seen !== values) {
    // Only outside changes (another version loaded) reset the text, never what is being typed.
    setSeen(values);
    if (JSON.stringify(parseValues(text)) !== JSON.stringify(values)) {
      setText(values.join("\n"));
    }
  }
  return (
    <div className="flex flex-col gap-1">
      <Textarea
        aria-label={label}
        value={text}
        rows={Math.min(Math.max(values.length, 2), 8)}
        disabled={readOnly}
        className="font-mono text-xs"
        onChange={(event) => {
          setText(event.target.value);
          onChange(parseValues(event.target.value));
        }}
      />
      <p className="text-xs text-muted-foreground">One allowed value per line (up to 100).</p>
    </div>
  );
}

function typeOptions(canNest: boolean, forItems: boolean) {
  return FIELD_TYPES.filter(
    (option) => (canNest || option.value !== "object") && !(forItems && option.value === "array"),
  );
}

function FieldRow({
  field,
  path,
  keyPath,
  depth,
  isFirst,
  isLast,
  ...tree
}: TreeProps & {
  field: FieldDef;
  path: FieldPath;
  keyPath: string;
  depth: number;
  isFirst: boolean;
  isLast: boolean;
}) {
  const { root, onChange, problems, readOnly } = tree;
  const messages = problems.get(path.join("."));
  const canNest = depth < MAX_DEPTH;
  const set = (change: (current: FieldDef) => FieldDef) => {
    onChange(updateField(root, path, change));
  };
  const items: ItemDef | null | undefined = field.items;
  const children =
    field.type === "object"
      ? (field.fields ?? [])
      : field.type === "array" && items?.type === "object"
        ? (items.fields ?? [])
        : null;
  const label = keyPath || "new field";

  return (
    <li
      className={cn(
        "flex flex-col gap-2 rounded-lg border bg-background p-3",
        messages && "border-destructive/50 bg-destructive/5",
      )}
      data-field-path={path.join(".")}
    >
      <div className="flex flex-wrap items-center gap-2">
        <Input
          aria-label={`Key of ${label}`}
          value={field.key}
          disabled={readOnly}
          maxLength={64}
          className="h-8 w-48 font-mono text-xs"
          onChange={(event) => {
            const key = event.target.value;
            set((current) => ({ ...current, key }));
          }}
        />
        <NativeSelect
          aria-label={`Type of ${label}`}
          value={field.type}
          disabled={readOnly}
          className="h-8 w-44"
          onChange={(event) => {
            const type = event.target.value as FieldType;
            set((current) => {
              const next = changeType(current, type);
              return type === "array" && !canNest ? { ...next, items: { type: "string" } } : next;
            });
          }}
        >
          {typeOptions(canNest || field.type === "object", false).map((option) => (
            <option key={option.value} value={option.value}>
              {option.label}
            </option>
          ))}
        </NativeSelect>
        <label className="flex items-center gap-1.5 text-sm">
          <input
            type="checkbox"
            aria-label={`${label} is required`}
            checked={field.required}
            disabled={readOnly}
            onChange={(event) => {
              const required = event.target.checked;
              set((current) => ({ ...current, required }));
            }}
          />
          Required
        </label>
        {!readOnly && (
          <div className="ml-auto flex items-center">
            <Button
              type="button"
              variant="ghost"
              size="icon"
              className="size-8"
              aria-label={`Move ${label} up`}
              disabled={isFirst}
              onClick={() => {
                onChange(moveField(root, path, -1));
              }}
            >
              <ArrowUp aria-hidden />
            </Button>
            <Button
              type="button"
              variant="ghost"
              size="icon"
              className="size-8"
              aria-label={`Move ${label} down`}
              disabled={isLast}
              onClick={() => {
                onChange(moveField(root, path, 1));
              }}
            >
              <ArrowDown aria-hidden />
            </Button>
            <Button
              type="button"
              variant="ghost"
              size="icon"
              className="size-8"
              aria-label={`Remove ${label}`}
              onClick={() => {
                onChange(removeField(root, path));
              }}
            >
              <Trash2 aria-hidden />
            </Button>
          </div>
        )}
      </div>
      <Input
        aria-label={`Description of ${label}`}
        placeholder="What the model should extract (sent with the schema)"
        value={field.description ?? ""}
        maxLength={MAX_DESCRIPTION}
        disabled={readOnly}
        className="h-8 text-sm"
        onChange={(event) => {
          const description = event.target.value;
          set((current) => ({ ...current, description: description || null }));
        }}
      />
      {field.type === "enum" && (
        <ValuesInput
          label={`Allowed values of ${label}`}
          values={field.values ?? []}
          readOnly={readOnly}
          onChange={(values) => {
            set((current) => ({ ...current, values }));
          }}
        />
      )}
      {field.type === "array" && items && (
        <div className="flex flex-wrap items-center gap-2 text-sm">
          <span className="text-muted-foreground">Each entry is</span>
          <NativeSelect
            aria-label={`Entries of ${label}`}
            value={items.type}
            disabled={readOnly}
            className="h-8 w-44"
            onChange={(event) => {
              const type = event.target.value as FieldType;
              set((current) => ({
                ...current,
                items: changeItemType(current.items ?? { type: "string" }, type),
              }));
            }}
          >
            {typeOptions(canNest, true).map((option) => (
              <option key={option.value} value={option.value}>
                {option.value === "object" ? "A row of fields" : option.label}
              </option>
            ))}
          </NativeSelect>
        </div>
      )}
      {field.type === "array" && items?.type === "enum" && (
        <ValuesInput
          label={`Allowed values of ${label} entries`}
          values={items.values ?? []}
          readOnly={readOnly}
          onChange={(values) => {
            set((current) => ({ ...current, items: { ...(current.items ?? items), values } }));
          }}
        />
      )}
      {messages && (
        <ul className="text-xs text-destructive" aria-label={`Problems of ${label}`}>
          {messages.map((message) => (
            <li key={message}>{message}</li>
          ))}
        </ul>
      )}
      {children !== null && (
        <FieldList
          {...tree}
          fields={children}
          parent={path}
          parentKeyPath={field.type === "array" ? `${keyPath}[]` : keyPath}
          depth={depth + 1}
        />
      )}
    </li>
  );
}

function FieldList({
  fields,
  parent,
  parentKeyPath,
  depth,
  ...tree
}: TreeProps & { fields: FieldDef[]; parent: FieldPath; parentKeyPath: string; depth: number }) {
  return (
    <div className={cn("flex flex-col gap-2", depth > 1 && "border-l-2 pl-3")}>
      <ol className="flex flex-col gap-2">
        {fields.map((field, index) => (
          <FieldRow
            // Keys can be edited (and duplicated while typing); the position identifies the row.
            key={index}
            {...tree}
            field={field}
            path={[...parent, index]}
            keyPath={parentKeyPath ? `${parentKeyPath}.${field.key}` : field.key}
            depth={depth}
            isFirst={index === 0}
            isLast={index === fields.length - 1}
          />
        ))}
      </ol>
      {!tree.readOnly && (
        <Button
          type="button"
          variant="outline"
          size="sm"
          className="self-start"
          onClick={() => {
            tree.onChange(addField(tree.root, parent));
          }}
        >
          <Plus aria-hidden />
          {depth === 1 ? "Add field" : `Add field to ${parentKeyPath}`}
        </Button>
      )}
    </div>
  );
}

/** The builder's field tree (Appendix B.2): keys, types, required, descriptions, enum values, groups and
 * lists, nested at most three levels deep. */
export function FieldEditor(props: TreeProps) {
  return <FieldList {...props} fields={props.root} parent={[]} parentKeyPath="" depth={1} />;
}
