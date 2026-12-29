import { FlagIcon } from "@phosphor-icons/react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useId, useState, type FormEvent } from "react";
import { consoleApi, correctionsKey, type Correction, type CorrectionProblem } from "../lib/console-api";
import { errorMessage } from "../lib/format";
import type { TranscriptLine } from "./Transcript";
import { Button, Field, TextArea } from "./ui";

const PROBLEMS: { value: CorrectionProblem; label: string }[] = [
  { value: "wrong_answer", label: "The answer was wrong" },
  { value: "should_have_handed_off", label: "It should have gone to a person" },
  { value: "should_not_have_handed_off", label: "It didn't need a person" },
];

const lines = (text: string) => text.split("\n").map((l) => l.trim()).filter(Boolean);

/** Sits under one AI reply in the transcript. What staff write here is saved
 * as a test case, so it asks for facts that can be checked, not an opinion. */
export function CorrectReply({
  message,
  ticketId,
  saved,
}: {
  message: TranscriptLine;
  ticketId: number;
  saved: Correction | undefined;
}) {
  const [open, setOpen] = useState(false);
  if (open) {
    return <CorrectionForm message={message} ticketId={ticketId} saved={saved} onClose={() => setOpen(false)} />;
  }
  return (
    <div className="mt-1 flex flex-wrap items-center gap-x-2 text-xs">
      {saved && (
        <span className="inline-flex items-center gap-1.5 font-medium text-accent-strong">
          <FlagIcon size={13} weight="fill" aria-hidden />
          {PROBLEMS.find((p) => p.value === saved.problem)?.label}
        </span>
      )}
      <button
        type="button"
        onClick={() => setOpen(true)}
        className="-ml-1 inline-flex min-h-11 items-center gap-1.5 rounded-[3px] px-1 text-ink-3 transition-colors hover:text-ink sm:min-h-7 [span+&]:ml-0"
      >
        {saved ? (
          "Edit correction"
        ) : (
          <>
            <FlagIcon size={13} aria-hidden />
            Mark as wrong
          </>
        )}
      </button>
    </div>
  );
}

function CorrectionForm({
  message,
  ticketId,
  saved,
  onClose,
}: {
  message: TranscriptLine;
  ticketId: number;
  saved: Correction | undefined;
  onClose: () => void;
}) {
  const id = useId();
  const queryClient = useQueryClient();
  const [problem, setProblem] = useState<CorrectionProblem>(saved?.problem ?? "wrong_answer");
  const [mustSay, setMustSay] = useState(saved?.eval_case.must_mention.join("\n") ?? "");
  const [mustNotSay, setMustNotSay] = useState(saved?.eval_case.must_not_mention.join("\n") ?? "");
  const [note, setNote] = useState(saved?.note ?? "");

  const checksReply = problem !== "should_have_handed_off";
  const save = useMutation({
    mutationFn: () =>
      consoleApi.saveCorrection({
        message_id: message.id,
        problem,
        must_say: checksReply ? lines(mustSay) : [],
        must_not_say: checksReply ? lines(mustNotSay) : [],
        note,
      }),
    onSuccess: async () => {
      await queryClient.invalidateQueries({ queryKey: correctionsKey(ticketId) });
      onClose();
    },
  });
  const incomplete = problem === "wrong_answer" && !lines(mustSay).length && !lines(mustNotSay).length;

  function submit(e: FormEvent) {
    e.preventDefault();
    if (!incomplete && !save.isPending) save.mutate();
  }

  return (
    <form
      onSubmit={submit}
      aria-label="Correct this reply"
      className="mt-3 max-w-[68ch] space-y-4 border-l-2 border-accent pl-4"
    >
      <fieldset>
        <legend className="text-xs font-medium text-ink-2">What went wrong?</legend>
        <div className="mt-1 flex flex-col sm:flex-row sm:flex-wrap sm:gap-x-5">
          {PROBLEMS.map((p, i) => (
            <label key={p.value} className="flex min-h-11 cursor-pointer items-center gap-2 text-sm text-ink sm:min-h-8">
              <input
                type="radio"
                name={`${id}-problem`}
                autoFocus={i === 0}
                checked={problem === p.value}
                onChange={() => setProblem(p.value)}
                className="size-4 accent-ink"
              />
              {p.label}
            </label>
          ))}
        </div>
      </fieldset>

      {checksReply && (
        <div className="grid gap-4 sm:grid-cols-2">
          <Field label="A right answer must say" htmlFor={`${id}-say`} hint="Short facts, one per line.">
            <TextArea
              id={`${id}-say`}
              rows={2}
              value={mustSay}
              onChange={(e) => setMustSay(e.target.value)}
              placeholder="5 to 7 business days"
            />
          </Field>
          <Field label="It must not say" htmlFor={`${id}-not`} hint="Copy the wrong part of the reply.">
            <TextArea id={`${id}-not`} rows={2} value={mustNotSay} onChange={(e) => setMustNotSay(e.target.value)} />
          </Field>
        </div>
      )}

      <Field label="Note for the team (optional)" htmlFor={`${id}-note`}>
        <TextArea id={`${id}-note`} rows={2} maxLength={1000} value={note} onChange={(e) => setNote(e.target.value)} />
      </Field>

      {save.isError && (
        <p role="alert" className="text-sm text-accent-strong">
          {errorMessage(save.error)}
        </p>
      )}

      <div className="flex flex-wrap items-center gap-2">
        <Button type="submit" variant="primary" disabled={incomplete || save.isPending}>
          {save.isPending ? "Saving…" : "Save correction"}
        </Button>
        <Button variant="quiet" onClick={onClose}>
          Cancel
        </Button>
        <p className="text-xs text-ink-3">Saved as a test, so this mistake is checked for from now on.</p>
      </div>
    </form>
  );
}
