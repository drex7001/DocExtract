import { Plus, Trash2 } from "lucide-react";
import { type ReactNode, useState } from "react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { NativeSelect } from "@/components/ui/select";
import {
  isCurrencyText,
  isDate,
  isNumeric,
  isObjectArray,
  isScalar,
  isText,
  MAX_DESCRIPTION,
  newRule,
  type PathOption,
  pathOptions,
  type Rule,
  RULE_TYPES,
  type RuleType,
  type Definition,
} from "@/lib/template-builder";
import { cn } from "@/lib/utils";

interface Choice {
  value: string;
  label: string;
}

/** A select of field paths; a value the definition no longer has stays visible, marked missing. */
function PathSelect({
  label,
  value,
  choices,
  readOnly,
  onChange,
  emptyLabel,
}: {
  label: string;
  value: string;
  choices: Choice[];
  readOnly: boolean;
  onChange: (value: string) => void;
  emptyLabel?: string;
}) {
  const known = choices.some((choice) => choice.value === value);
  return (
    <NativeSelect
      aria-label={label}
      value={value}
      disabled={readOnly}
      className="h-8"
      onChange={(event) => {
        onChange(event.target.value);
      }}
    >
      {(emptyLabel !== undefined || (!known && value === "")) && (
        <option value="">{emptyLabel ?? "— choose a field —"}</option>
      )}
      {!known && value !== "" && <option value={value}>{value} (not in the template)</option>}
      {choices.map((choice) => (
        <option key={choice.value} value={choice.value}>
          {choice.label}
        </option>
      ))}
    </NativeSelect>
  );
}

function Row({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="grid items-center gap-1.5 sm:grid-cols-[9rem_1fr]">
      <span className="text-sm text-muted-foreground">{label}</span>
      <div className="flex min-w-0 flex-wrap items-center gap-2">{children}</div>
    </div>
  );
}

function DecimalInput({
  label,
  value,
  readOnly,
  onChange,
  placeholder,
}: {
  label: string;
  value: string | null | undefined;
  readOnly: boolean;
  onChange: (value: string | null) => void;
  placeholder?: string;
}) {
  return (
    <Input
      aria-label={label}
      value={value ?? ""}
      inputMode="decimal"
      placeholder={placeholder}
      disabled={readOnly}
      className="h-8 w-32 text-right tabular-nums"
      onChange={(event) => {
        onChange(event.target.value.trim() === "" ? null : event.target.value.trim());
      }}
    />
  );
}

function paths(options: PathOption[], accept: (option: PathOption) => boolean): Choice[] {
  return options.filter(accept).map((option) => ({ value: option.path, label: option.path }));
}

/** The fields of one rule type (Appendix B.4). */
function RuleFields({
  rule,
  options,
  readOnly,
  onChange,
}: {
  rule: Rule;
  options: PathOption[];
  readOnly: boolean;
  onChange: (rule: Rule) => void;
}) {
  const label = (what: string) => `${what} of rule ${rule.id}`;
  const numeric = paths(options, isNumeric);
  const tolerance =
    "tolerance" in rule ? (
      <Row label="Tolerance">
        <DecimalInput
          label={label("Tolerance")}
          value={rule.tolerance}
          readOnly={readOnly}
          onChange={(value) => {
            onChange({ ...rule, tolerance: value ?? "0" });
          }}
        />
        <span className="text-xs text-muted-foreground">allowed difference, e.g. 0.02</span>
      </Row>
    ) : null;

  switch (rule.type) {
    case "sum_equals": {
      const arrays = options.filter(isObjectArray);
      const columns = (arrays.find((option) => option.path === rule.array)?.itemFields ?? [])
        .filter((field) => isNumeric(field))
        .map((field) => ({ value: field.key, label: field.key }));
      return (
        <>
          <Row label="List">
            <PathSelect
              label={label("List")}
              value={rule.array}
              choices={arrays.map((option) => ({ value: option.path, label: option.path }))}
              readOnly={readOnly}
              onChange={(array) => {
                onChange({ ...rule, array, item_field: "" });
              }}
            />
          </Row>
          <Row label="Column">
            <PathSelect
              label={label("Column")}
              value={rule.item_field}
              choices={columns}
              readOnly={readOnly}
              onChange={(item_field) => {
                onChange({ ...rule, item_field });
              }}
            />
          </Row>
          <Row label="Adds up to">
            <PathSelect
              label={label("Target")}
              value={rule.target}
              choices={numeric}
              readOnly={readOnly}
              onChange={(target) => {
                onChange({ ...rule, target });
              }}
            />
          </Row>
          {tolerance}
        </>
      );
    }
    case "add_equals":
      return (
        <>
          <Row label="Operands">
            <div className="flex w-full flex-col gap-2">
              {rule.operands.map((operand, index) => {
                const minus = operand.startsWith("-");
                const path = operand.replace(/^-/, "");
                const update = (sign: boolean, value: string) => {
                  const operands = [...rule.operands];
                  operands[index] = `${sign ? "-" : ""}${value}`;
                  onChange({ ...rule, operands });
                };
                return (
                  <div key={index} className="flex items-center gap-2">
                    <NativeSelect
                      aria-label={label(`Sign of operand ${index + 1}`)}
                      value={minus ? "-" : "+"}
                      disabled={readOnly}
                      className="h-8 w-16"
                      onChange={(event) => {
                        update(event.target.value === "-", path);
                      }}
                    >
                      <option value="+">+</option>
                      <option value="-">−</option>
                    </NativeSelect>
                    <PathSelect
                      label={label(`Operand ${index + 1}`)}
                      value={path}
                      choices={numeric}
                      readOnly={readOnly}
                      onChange={(value) => {
                        update(minus, value);
                      }}
                    />
                    {!readOnly && rule.operands.length > 1 && (
                      <Button
                        type="button"
                        variant="ghost"
                        size="icon"
                        className="size-8 shrink-0"
                        aria-label={label(`Remove operand ${index + 1}`)}
                        onClick={() => {
                          onChange({
                            ...rule,
                            operands: rule.operands.filter((_, position) => position !== index),
                          });
                        }}
                      >
                        <Trash2 aria-hidden />
                      </Button>
                    )}
                  </div>
                );
              })}
              {!readOnly && rule.operands.length < 10 && (
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  className="self-start"
                  onClick={() => {
                    onChange({ ...rule, operands: [...rule.operands, numeric[0]?.value ?? ""] });
                  }}
                >
                  <Plus aria-hidden />
                  Add operand
                </Button>
              )}
            </div>
          </Row>
          <Row label="Equals">
            <PathSelect
              label={label("Target")}
              value={rule.target}
              choices={numeric}
              readOnly={readOnly}
              onChange={(target) => {
                onChange({ ...rule, target });
              }}
            />
          </Row>
          {tolerance}
        </>
      );
    case "multiply_equals": {
      const arrays = options.filter(isObjectArray);
      const scope = rule.array ?? "";
      const factorChoices = scope
        ? (arrays.find((option) => option.path === scope)?.itemFields ?? [])
            .filter((field) => isNumeric(field))
            .map((field) => ({ value: field.key, label: field.key }))
        : options
            .filter((option) => isNumeric(option) && !option.path.includes("."))
            .map((option) => ({ value: option.path, label: option.path }));
      return (
        <>
          <Row label="Applies to">
            <PathSelect
              label={label("Scope")}
              value={scope}
              emptyLabel="Top-level fields"
              choices={arrays.map((option) => ({
                value: option.path,
                label: `Each row of ${option.path}`,
              }))}
              readOnly={readOnly}
              onChange={(array) => {
                onChange({ ...rule, array: array || null, factors: ["", ""], target: "" });
              }}
            />
          </Row>
          <Row label="Factors">
            {rule.factors.map((factor, index) => (
              <PathSelect
                key={index}
                label={label(`Factor ${index + 1}`)}
                value={factor}
                choices={factorChoices}
                readOnly={readOnly}
                onChange={(value) => {
                  const factors = [...rule.factors];
                  factors[index] = value;
                  onChange({ ...rule, factors });
                }}
              />
            ))}
            {!readOnly && rule.factors.length < 5 && (
              <Button
                type="button"
                variant="outline"
                size="sm"
                onClick={() => {
                  onChange({ ...rule, factors: [...rule.factors, ""] });
                }}
              >
                <Plus aria-hidden />
                Factor
              </Button>
            )}
          </Row>
          <Row label="Equals">
            <PathSelect
              label={label("Target")}
              value={rule.target}
              choices={factorChoices}
              readOnly={readOnly}
              onChange={(target) => {
                onChange({ ...rule, target });
              }}
            />
          </Row>
          {tolerance}
        </>
      );
    }
    case "date_order":
      return (
        <>
          <Row label="Earlier date">
            <PathSelect
              label={label("Earlier date")}
              value={rule.earlier}
              choices={paths(options, isDate)}
              readOnly={readOnly}
              onChange={(earlier) => {
                onChange({ ...rule, earlier });
              }}
            />
          </Row>
          <Row label="Later date">
            <PathSelect
              label={label("Later date")}
              value={rule.later}
              choices={paths(options, isDate)}
              readOnly={readOnly}
              onChange={(later) => {
                onChange({ ...rule, later });
              }}
            />
          </Row>
          <Row label="">
            <label className="flex items-center gap-2 text-sm">
              <input
                type="checkbox"
                checked={rule.allow_equal}
                disabled={readOnly}
                onChange={(event) => {
                  onChange({ ...rule, allow_equal: event.target.checked });
                }}
              />
              The same day is fine
            </label>
          </Row>
        </>
      );
    case "regex":
      return (
        <>
          <Row label="Field">
            <PathSelect
              label={label("Field")}
              value={rule.field}
              choices={paths(options, isText)}
              readOnly={readOnly}
              onChange={(field) => {
                onChange({ ...rule, field });
              }}
            />
          </Row>
          <Row label="Pattern">
            <Input
              aria-label={label("Pattern")}
              value={rule.pattern}
              maxLength={200}
              disabled={readOnly}
              className="h-8 font-mono text-xs"
              onChange={(event) => {
                onChange({ ...rule, pattern: event.target.value });
              }}
            />
            <span className="text-xs text-muted-foreground">
              RE2 syntax: no backreferences or lookarounds. Anchor with ^ and $ to match the whole
              value.
            </span>
          </Row>
        </>
      );
    case "range":
      return (
        <>
          <Row label="Field">
            <PathSelect
              label={label("Field")}
              value={rule.field}
              choices={numeric}
              readOnly={readOnly}
              onChange={(field) => {
                onChange({ ...rule, field });
              }}
            />
          </Row>
          <Row label="Between">
            <DecimalInput
              label={label("Minimum")}
              value={rule.min}
              placeholder="no minimum"
              readOnly={readOnly}
              onChange={(min) => {
                onChange({ ...rule, min });
              }}
            />
            <span className="text-sm text-muted-foreground">and</span>
            <DecimalInput
              label={label("Maximum")}
              value={rule.max}
              placeholder="no maximum"
              readOnly={readOnly}
              onChange={(max) => {
                onChange({ ...rule, max });
              }}
            />
          </Row>
        </>
      );
    case "required_if": {
      const condition = options.find((option) => option.path === rule.if_field);
      const equals = rule.if_equals;
      return (
        <>
          <Row label="Field">
            <PathSelect
              label={label("Field")}
              value={rule.field}
              choices={options.map((option) => ({ value: option.path, label: option.path }))}
              readOnly={readOnly}
              onChange={(field) => {
                onChange({ ...rule, field });
              }}
            />
          </Row>
          <Row label="Is required if">
            <PathSelect
              label={label("Condition field")}
              value={rule.if_field}
              choices={paths(options, isScalar)}
              readOnly={readOnly}
              onChange={(if_field) => {
                onChange({ ...rule, if_field, if_equals: null });
              }}
            />
          </Row>
          <Row label="Has the value">
            <Input
              aria-label={label("Condition value")}
              value={equals === null || equals === undefined ? "" : String(equals)}
              placeholder="any value"
              disabled={readOnly}
              className="h-8 w-48"
              onChange={(event) => {
                const raw = event.target.value;
                const value =
                  raw === ""
                    ? null
                    : condition?.type === "boolean" && (raw === "true" || raw === "false")
                      ? raw === "true"
                      : raw;
                onChange({ ...rule, if_equals: value });
              }}
            />
          </Row>
        </>
      );
    }
    case "one_of_present": {
      const choices = options.map((option) => option.path);
      return (
        <Row label="At least one of">
          <div className="flex flex-wrap gap-x-4 gap-y-1">
            {choices.map((path) => (
              <label key={path} className="flex items-center gap-1.5 text-sm">
                <input
                  type="checkbox"
                  checked={rule.fields.includes(path)}
                  disabled={readOnly}
                  onChange={(event) => {
                    const fields = event.target.checked
                      ? [...rule.fields, path]
                      : rule.fields.filter((item) => item !== path);
                    onChange({ ...rule, fields });
                  }}
                />
                <code className="text-xs">{path}</code>
              </label>
            ))}
          </div>
        </Row>
      );
    }
    case "iso_currency":
      return (
        <Row label="Field">
          <PathSelect
            label={label("Field")}
            value={rule.field}
            choices={paths(options, isCurrencyText)}
            readOnly={readOnly}
            onChange={(field) => {
              onChange({ ...rule, field });
            }}
          />
        </Row>
      );
  }
}

function RuleCard({
  rule,
  options,
  problems,
  readOnly,
  onChange,
  onRemove,
}: {
  rule: Rule;
  options: PathOption[];
  problems: string[] | undefined;
  readOnly: boolean;
  onChange: (rule: Rule) => void;
  onRemove: () => void;
}) {
  const kind = RULE_TYPES.find((type) => type.value === rule.type);
  return (
    <li
      className={cn(
        "flex flex-col gap-3 rounded-lg border p-4",
        problems && "border-destructive/50 bg-destructive/5",
      )}
      aria-label={`Rule ${rule.id}`}
    >
      <div className="flex flex-wrap items-start gap-2">
        <div className="min-w-0 flex-1">
          <p className="text-sm font-medium">{kind?.label ?? rule.type}</p>
          <p className="text-xs text-muted-foreground">{kind?.help}</p>
        </div>
        {!readOnly && (
          <Button
            type="button"
            variant="ghost"
            size="icon"
            className="size-8"
            aria-label={`Remove rule ${rule.id}`}
            onClick={onRemove}
          >
            <Trash2 aria-hidden />
          </Button>
        )}
      </div>
      <Row label="Id">
        <Input
          aria-label={`Id of rule ${rule.id}`}
          value={rule.id}
          maxLength={64}
          disabled={readOnly}
          className="h-8 w-48 font-mono text-xs"
          onChange={(event) => {
            onChange({ ...rule, id: event.target.value });
          }}
        />
        <NativeSelect
          aria-label={`Severity of rule ${rule.id}`}
          value={rule.severity}
          disabled={readOnly}
          className="h-8 w-48"
          onChange={(event) => {
            onChange({ ...rule, severity: event.target.value === "warning" ? "warning" : "error" });
          }}
        >
          <option value="error">Error (review, escalation)</option>
          <option value="warning">Warning (shown only)</option>
        </NativeSelect>
      </Row>
      <RuleFields rule={rule} options={options} readOnly={readOnly} onChange={onChange} />
      <Row label="Note">
        <Input
          aria-label={`Description of rule ${rule.id}`}
          value={rule.description ?? ""}
          placeholder="Optional: why this check exists"
          maxLength={MAX_DESCRIPTION}
          disabled={readOnly}
          className="h-8"
          onChange={(event) => {
            onChange({ ...rule, description: event.target.value || null });
          }}
        />
      </Row>
      {problems && (
        <ul className="text-xs text-destructive" aria-label={`Problems of rule ${rule.id}`}>
          {problems.map((message) => (
            <li key={message}>{message}</li>
          ))}
        </ul>
      )}
    </li>
  );
}

/** The builder's validation rules (Appendix B.4): no expressions or code — one form per rule type. */
export function RuleEditor({
  definition,
  onChange,
  problems,
  readOnly,
}: {
  definition: Definition;
  onChange: (rules: Rule[]) => void;
  problems: Map<number, string[]>;
  readOnly: boolean;
}) {
  const options = pathOptions(definition.fields);
  const [adding, setAdding] = useState<RuleType>("add_equals");
  const rules = definition.rules;
  return (
    <div className="flex flex-col gap-4">
      {rules.length === 0 && (
        <p className="rounded-lg border border-dashed p-6 text-sm text-muted-foreground">
          No rules. Rules catch extraction mistakes — totals that don't add up, dates in the wrong
          order — and send the document to review or to a stronger model.
        </p>
      )}
      <ol className="flex flex-col gap-3">
        {rules.map((rule, index) => (
          <RuleCard
            key={index}
            rule={rule}
            options={options}
            problems={problems.get(index)}
            readOnly={readOnly}
            onChange={(next) => {
              onChange(rules.map((current, position) => (position === index ? next : current)));
            }}
            onRemove={() => {
              onChange(rules.filter((_, position) => position !== index));
            }}
          />
        ))}
      </ol>
      {!readOnly && (
        <div className="flex flex-wrap items-end gap-2">
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="new-rule-type">New rule</Label>
            <NativeSelect
              id="new-rule-type"
              value={adding}
              className="w-56"
              onChange={(event) => {
                setAdding(event.target.value as RuleType);
              }}
            >
              {RULE_TYPES.map((type) => (
                <option key={type.value} value={type.value}>
                  {type.label}
                </option>
              ))}
            </NativeSelect>
          </div>
          <Button
            type="button"
            variant="outline"
            disabled={rules.length >= 50}
            onClick={() => {
              onChange([...rules, newRule(adding, definition)]);
            }}
          >
            <Plus aria-hidden />
            Add rule
          </Button>
        </div>
      )}
    </div>
  );
}
