import { Plus, Trash2 } from "lucide-react";

import type { FieldDef, ItemDef, TemplateDefinition } from "@/api/client";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { NativeSelect } from "@/components/ui/select";
import {
  type DataObject,
  emptyValue,
  fieldId,
  getAt,
  isNumericType,
  type PathPart,
  pathString,
  setAt,
} from "@/lib/data";
import { humanize } from "@/lib/format";
import { cn } from "@/lib/utils";

/** Messages per field path (`line_items[0].amount`): failed checks, missing required fields, type problems. */
export type FieldProblems = Map<string, string[]>;

interface FieldProps {
  path: PathPart[];
  data: DataObject;
  onChange: (next: DataObject) => void;
  problems: FieldProblems;
  readOnly: boolean;
}

function placeholder(type: string): string | undefined {
  if (type === "date") {
    return "YYYY-MM-DD";
  }
  if (type === "datetime") {
    return "YYYY-MM-DDThh:mm:ssZ";
  }
  if (type === "currency") {
    return "ISO 4217, e.g. EUR";
  }
  if (isNumericType(type)) {
    return type === "integer" ? "0" : "0.00";
  }
  return undefined;
}

function text(value: unknown): string {
  if (value === null || value === undefined) {
    return "";
  }
  if (typeof value === "string") {
    return value;
  }
  if (typeof value === "number" || typeof value === "boolean") {
    return String(value);
  }
  return JSON.stringify(value);
}

/** One scalar value: a text input (numbers stay decimal strings, D-017), or a select for enums/booleans. */
function ScalarControl({
  field,
  path,
  data,
  onChange,
  problems,
  readOnly,
  label,
  compact = false,
}: FieldProps & { field: FieldDef | ItemDef; label: string; compact?: boolean }) {
  const id = fieldId(path);
  const messages = problems.get(pathString(path));
  const value = getAt(data, path);
  const invalid = messages !== undefined;
  const common = {
    id,
    "aria-invalid": invalid || undefined,
    "aria-describedby": invalid ? `${id}-problems` : undefined,
    "aria-label": compact ? label : undefined,
    disabled: readOnly,
    className: cn(
      compact && "h-8 px-2",
      compact && (isNumericType(field.type) ? "min-w-20" : "min-w-40"),
      invalid && "bg-destructive/5",
    ),
  };
  const set = (next: unknown) => {
    onChange(setAt(data, path, next) as DataObject);
  };

  let control;
  if (field.type === "enum" || field.type === "boolean") {
    const options =
      field.type === "boolean"
        ? [
            ["true", "Yes"],
            ["false", "No"],
          ]
        : (field.values ?? []).map((option) => [option, option]);
    const current = text(value);
    control = (
      <NativeSelect
        {...common}
        value={current}
        onChange={(event) => {
          const raw = event.target.value;
          set(raw === "" ? null : field.type === "boolean" ? raw === "true" : raw);
        }}
      >
        <option value="">—</option>
        {options.map(([optionValue = "", optionLabel]) => (
          <option key={optionValue} value={optionValue}>
            {optionLabel}
          </option>
        ))}
        {current !== "" && !options.some(([optionValue]) => optionValue === current) && (
          <option value={current}>{current} (not allowed)</option>
        )}
      </NativeSelect>
    );
  } else {
    control = (
      <Input
        {...common}
        value={text(value)}
        inputMode={isNumericType(field.type) ? "decimal" : undefined}
        placeholder={placeholder(field.type)}
        className={cn(common.className, isNumericType(field.type) && "text-right tabular-nums")}
        onChange={(event) => {
          set(event.target.value === "" ? null : event.target.value);
        }}
      />
    );
  }

  if (compact) {
    return (
      <div className="flex flex-col gap-0.5">
        {control}
        {messages && (
          <span id={`${id}-problems`} className="sr-only">
            {messages.join("; ")}
          </span>
        )}
      </div>
    );
  }
  const required = "required" in field && field.required;
  return (
    <div className="flex flex-col gap-1.5">
      <Label htmlFor={id} title={field.description ?? undefined}>
        {label}
        {required && (
          <span className="text-destructive" aria-label="required">
            *
          </span>
        )}
      </Label>
      {control}
      {messages && (
        <p id={`${id}-problems`} className="text-xs text-destructive">
          {messages.join("; ")}
        </p>
      )}
    </div>
  );
}

interface Column {
  parts: string[];
  field: FieldDef;
  label: string;
}

function columnsOf(fields: readonly FieldDef[], prefix: string[] = []): Column[] {
  return fields.flatMap((field) =>
    field.type === "object" && field.fields
      ? columnsOf(field.fields, [...prefix, field.key])
      : field.type === "array"
        ? []
        : [
            {
              parts: [...prefix, field.key],
              field,
              label: [...prefix, field.key].map(humanize).join(" · "),
            },
          ],
  );
}

/** An array of objects as an editable grid (line items); an array of scalars as a list. */
function ArrayField({ field, ...props }: FieldProps & { field: FieldDef }) {
  const { path, data, onChange, problems, readOnly } = props;
  const items = field.items;
  const raw = getAt(data, path);
  const rows = Array.isArray(raw) ? (raw as unknown[]) : [];
  const label = humanize(field.key);
  const arrayMessages = problems.get(pathString(path));
  if (!items) {
    return null;
  }
  const add = () => {
    onChange(setAt(data, path, [...rows, emptyValue(items)]) as DataObject);
  };
  const remove = (index: number) => {
    onChange(
      setAt(
        data,
        path,
        rows.filter((_, position) => position !== index),
      ) as DataObject,
    );
  };
  const columns: Column[] = items.fields
    ? columnsOf(items.fields)
    : [
        {
          parts: [],
          field: { key: "value", type: items.type, required: false, values: items.values },
          label,
        },
      ];

  return (
    <fieldset className="flex min-w-0 flex-col gap-2" aria-label={label}>
      <legend className="mb-1 text-sm font-medium">
        {label}
        {field.required && <span className="text-destructive"> *</span>}
        <span className="ml-2 font-normal text-muted-foreground">
          {rows.length} {rows.length === 1 ? "row" : "rows"}
        </span>
      </legend>
      {arrayMessages && <p className="text-xs text-destructive">{arrayMessages.join("; ")}</p>}
      <div className="overflow-x-auto rounded-md border">
        <table className="w-full text-sm">
          <thead className="bg-muted/50 text-left text-xs text-muted-foreground">
            <tr>
              <th className="w-8 px-2 py-1.5">#</th>
              {columns.map((column) => (
                <th key={column.label} className="px-2 py-1.5 font-medium whitespace-nowrap">
                  {column.label}
                  {column.field.required && <span className="text-destructive"> *</span>}
                </th>
              ))}
              <th className="w-8" />
            </tr>
          </thead>
          <tbody>
            {rows.map((_row, index) => {
              const rowPath = [...path, index];
              const rowProblems = [...problems.keys()].some((key) =>
                key.startsWith(pathString(rowPath)),
              );
              return (
                <tr
                  key={index}
                  className={cn("border-t align-top", rowProblems && "bg-destructive/5")}
                >
                  <td className="px-2 py-1.5 text-xs text-muted-foreground tabular-nums">
                    {index + 1}
                  </td>
                  {columns.map((column) => (
                    <td key={column.label} className="px-1 py-1">
                      <ScalarControl
                        {...props}
                        compact
                        field={column.field}
                        path={[...rowPath, ...column.parts]}
                        label={`${column.label}, row ${index + 1}`}
                      />
                    </td>
                  ))}
                  <td className="px-1 py-1">
                    {!readOnly && (
                      <Button
                        type="button"
                        variant="ghost"
                        size="icon"
                        className="size-8"
                        aria-label={`Remove row ${index + 1}`}
                        onClick={() => {
                          remove(index);
                        }}
                      >
                        <Trash2 aria-hidden />
                      </Button>
                    )}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
      {!readOnly && (
        <Button type="button" variant="outline" size="sm" className="self-start" onClick={add}>
          <Plus aria-hidden />
          Add {items.fields ? "row" : "value"}
        </Button>
      )}
    </fieldset>
  );
}

function Fields({ fields, ...props }: FieldProps & { fields: readonly FieldDef[] }) {
  const scalars = fields.filter((field) => field.type !== "object" && field.type !== "array");
  const groups = fields.filter((field) => field.type === "object" || field.type === "array");
  return (
    <div className="flex flex-col gap-5">
      {scalars.length > 0 && (
        <div className="grid gap-4 sm:grid-cols-2">
          {scalars.map((field) => (
            <ScalarControl
              key={field.key}
              {...props}
              field={field}
              path={[...props.path, field.key]}
              label={humanize(field.key)}
            />
          ))}
        </div>
      )}
      {groups.map((field) =>
        field.type === "object" && field.fields ? (
          <fieldset key={field.key} className="flex min-w-0 flex-col gap-3 rounded-lg border p-4">
            <legend className="px-1 text-sm font-medium">{humanize(field.key)}</legend>
            <Fields {...props} fields={field.fields} path={[...props.path, field.key]} />
          </fieldset>
        ) : (
          <ArrayField key={field.key} {...props} field={field} path={[...props.path, field.key]} />
        ),
      )}
    </div>
  );
}

/** The form generated from the template definition (Appendix D → Document review). */
export function DataForm({
  definition,
  data,
  onChange,
  problems,
  readOnly,
}: {
  definition: TemplateDefinition;
  data: DataObject;
  onChange: (next: DataObject) => void;
  problems: FieldProblems;
  readOnly: boolean;
}) {
  return (
    <Fields
      fields={definition.fields}
      path={[]}
      data={data}
      onChange={onChange}
      problems={problems}
      readOnly={readOnly}
    />
  );
}
