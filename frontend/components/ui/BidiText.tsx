import { Fragment } from "react";

const REF = /((?:REC|RPT)-\d+)/g;

/**
 * Text of unknown direction (e.g. an Arabic notification stored before
 * notifications were translated, shown in the English UI; D11). The run takes
 * its direction from its own first strong character (`dir="auto"`), and each
 * record number is isolated left-to-right, so "REC-0049 -" never reorders
 * into "- REC-0049" or "0049-REC".
 */
export function BidiText({ text, className }: { text: string; className?: string }) {
  const parts = text.split(REF);
  return (
    <span dir="auto" className={className}>
      {parts.map((part, index) =>
        index % 2 === 1 ? (
          <bdi key={index} dir="ltr" className="font-mono">
            {part}
          </bdi>
        ) : (
          <Fragment key={index}>{part}</Fragment>
        )
      )}
    </span>
  );
}
