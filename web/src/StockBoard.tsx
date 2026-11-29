// The stock drawn as squares. Small drops get one square per unit; large ones
// share squares so the board stays readable. Squares empty from the end as
// units are taken. The server only tells us how many are left, not which, so
// the position of an empty square means nothing.
const MAX_SQUARES = 200;

type Props = {
  available: number;
  total: number;
  /** Show one square as this buyer's own (held or bought). */
  mine?: boolean;
  /** A small strip for lists, without the caption. */
  compact?: boolean;
};

export function StockBoard({ available, total, mine = false, compact = false }: Props) {
  const squares = Math.min(total, compact ? 40 : MAX_SQUARES);
  const unitsPerSquare = total / squares;
  const filled = Math.min(squares, Math.ceil(available / unitsPerSquare));
  const columns = compact ? squares : squares <= 100 ? 10 : 20;

  return (
    <div className={compact ? "board compact" : "board"}>
      <div
        className="board-grid"
        style={{ gridTemplateColumns: `repeat(${columns}, 1fr)` }}
        role="img"
        aria-label={`${available} of ${total} left`}
      >
        {Array.from({ length: squares }, (_, index) => {
          const kind = index < filled ? "left" : mine && index === filled ? "mine" : "gone";
          return <span key={index} className={`square ${kind}`} />;
        })}
      </div>
      {!compact && (
        <p className="board-key">
          <span className="square left" /> left
          <span className="square gone" /> taken
          {mine && (
            <>
              <span className="square mine" /> yours
            </>
          )}
          {unitsPerSquare > 1 && (
            <span className="board-scale">
              one square is about {Math.round(unitsPerSquare)} units
            </span>
          )}
        </p>
      )}
    </div>
  );
}
