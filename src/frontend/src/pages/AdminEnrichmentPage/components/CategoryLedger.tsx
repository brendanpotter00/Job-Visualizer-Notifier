import Box from '@mui/material/Box';
import ButtonBase from '@mui/material/ButtonBase';
import Collapse from '@mui/material/Collapse';
import Typography from '@mui/material/Typography';
import useMediaQuery from '@mui/material/useMediaQuery';
import type { EnrichmentSummary } from '../../../features/admin/adminApi';
import { BAR_FOG, formatScore } from './enrichmentFormat';
import {
  ALL_SELECTED,
  facetLabel,
  openCategory,
  selectionKey,
  type LedgerSelection,
} from './ledgerSelection';

interface CategoryLedgerProps {
  summary: EnrichmentSummary;
  selected: LedgerSelection;
  onSelect: (selection: LedgerSelection) => void;
}

// Name | labelled | bar | below threshold. On a phone the bar drops to its
// own line under the name so the numbers keep their width. Every row is its
// own grid, so the number columns are fixed widths: that is what lines them
// up from row to row.
const GRID_SX = {
  display: 'grid',
  alignItems: 'center',
  columnGap: 2,
  gridTemplateColumns: {
    xs: 'minmax(0, 1fr) 4.5rem 4.5rem',
    sm: 'minmax(9rem, 13rem) 4.5rem 1fr 4.5rem',
  },
  gridTemplateAreas: {
    xs: '"name labelled low" "bar bar bar"',
    sm: '"name labelled bar low"',
  },
} as const;

const NUMBER_SX = {
  fontVariantNumeric: 'tabular-nums',
  textAlign: 'right',
} as const;

/** How far a subcategory row's name sits in from its category's. */
const NESTED_INDENT = { xs: 1.5, sm: 2.5 } as const;
/** Its bar too on a phone, where the bar sits under the name; on a wider
 *  screen bars share one column and start together. */
const NESTED_BAR_INDENT = { xs: NESTED_INDENT.xs, sm: 0 } as const;

/**
 * The per-category breakdown, which is also the list's filter: each row is a
 * toggle. Selecting a category that has subcategories opens its subcategory
 * rows under it, plus a "No subcategory" row, each a toggle of its own.
 *
 * Bars: a category's bar is drawn on one scale (all labelled jobs), so its
 * length is that category's share. A subcategory's bar is drawn on its
 * category's scale, so it reads as a share of the category. Either way the
 * black part is the share scored below the threshold.
 */
export function CategoryLedger({ summary, selected, onSelect }: CategoryLedgerProps) {
  // Collapse writes its duration as an INLINE style, which no
  // `prefers-reduced-motion` stylesheet rule can outrank, so it is switched
  // off from here (the CompanyCandidateList pattern).
  const reduceMotion = useMediaQuery('(prefers-reduced-motion: reduce)');
  const selectedKey = selectionKey(selected);
  const open = openCategory(selected);
  const threshold = formatScore(summary.threshold, 1);

  return (
    <Box>
      <Box sx={{ ...GRID_SX, px: 1.5, pb: 1 }}>
        <Typography variant="body2" color="text.secondary" sx={{ gridArea: 'name' }}>
          Category
        </Typography>
        <Typography
          variant="body2"
          color="text.secondary"
          sx={{ gridArea: 'labelled', ...NUMBER_SX }}
        >
          Labelled
        </Typography>
        {/* The swatch is the bar's key: the black part of each bar is this
            column's number. The grey rest needs no key. */}
        <Box
          sx={{
            gridArea: 'low',
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'flex-end',
            gap: 0.75,
          }}
        >
          <Box aria-hidden sx={{ width: 10, height: 10, flexShrink: 0, bgcolor: 'common.black' }} />
          <Typography variant="body2" color="text.secondary" sx={{ whiteSpace: 'nowrap' }}>
            Below {threshold}
          </Typography>
        </Box>
      </Box>

      <Box role="group" aria-label="Filter the list by category">
        <LedgerRow
          name="All categories"
          labelled={summary.labelled}
          low={summary.lowConfidence}
          scale={summary.labelled}
          pressed={selectedKey === 'all'}
          onClick={() => onSelect(ALL_SELECTED)}
        />
        {summary.categories.map((category) => {
          const name = facetLabel(category.slug);
          const drillable = category.noSubcategory !== null;
          const isOpen = drillable && open === category.slug;
          const self: LedgerSelection = { kind: 'category', category: category.slug };
          return (
            <Box key={category.slug}>
              <LedgerRow
                name={name}
                labelled={category.labelled}
                low={category.lowConfidence}
                scale={summary.labelled}
                pressed={selectedKey === selectionKey(self)}
                expanded={drillable ? isOpen : undefined}
                onClick={() => onSelect(self)}
              />
              {drillable && (
                <Collapse in={isOpen} timeout={reduceMotion ? 0 : 'auto'} unmountOnExit>
                  <Box role="group" aria-label={`${name} subcategories`}>
                    {category.subcategories.map((sub) => {
                      const child: LedgerSelection = {
                        kind: 'subcategory',
                        category: category.slug,
                        subcategory: sub.slug,
                      };
                      return (
                        <LedgerRow
                          key={sub.slug}
                          nested
                          name={facetLabel(sub.slug)}
                          labelled={sub.labelled}
                          low={sub.lowConfidence}
                          scale={category.labelled}
                          pressed={selectedKey === selectionKey(child)}
                          onClick={() => onSelect(child)}
                        />
                      );
                    })}
                    {category.noSubcategory && (
                      <LedgerRow
                        nested
                        name="No subcategory"
                        labelled={category.noSubcategory.labelled}
                        low={category.noSubcategory.lowConfidence}
                        scale={category.labelled}
                        pressed={
                          selectedKey === selectionKey({ kind: 'none', category: category.slug })
                        }
                        onClick={() => onSelect({ kind: 'none', category: category.slug })}
                      />
                    )}
                  </Box>
                </Collapse>
              )}
            </Box>
          );
        })}
      </Box>
    </Box>
  );
}

interface LedgerRowProps {
  name: string;
  labelled: number;
  low: number;
  /** What a full-width bar stands for. */
  scale: number;
  pressed: boolean;
  /** Set only on a category that has subcategories: whether they are showing. */
  expanded?: boolean;
  /** A subcategory row: indented, one type size down. */
  nested?: boolean;
  onClick: () => void;
}

function LedgerRow({
  name,
  labelled,
  low,
  scale,
  pressed,
  expanded,
  nested = false,
  onClick,
}: LedgerRowProps) {
  const textVariant = nested ? 'body2' : 'body1';
  // An open category keeps its bold name while one of its rows is pressed,
  // so the open group stays legible as a group.
  const bold = pressed || expanded === true;
  return (
    <ButtonBase
      aria-pressed={pressed}
      aria-expanded={expanded}
      onClick={onClick}
      sx={{
        ...GRID_SX,
        rowGap: 0.75,
        width: '100%',
        px: 1.5,
        py: nested ? 1 : 1.25,
        textAlign: 'left',
        borderTop: 1,
        borderColor: 'divider',
        // Selected = a black rule on the left edge plus a grey fill, so the
        // active filter reads without relying on colour alone.
        boxShadow: pressed ? 'inset 3px 0 0 #000' : 'none',
        bgcolor: pressed ? 'background.paper' : 'transparent',
        '&:hover': { bgcolor: pressed ? 'background.paper' : 'action.hover' },
        '&.Mui-focusVisible': { outline: '2px solid #000', outlineOffset: -2 },
      }}
    >
      <Typography
        variant={textVariant}
        sx={{
          gridArea: 'name',
          pl: nested ? NESTED_INDENT : 0,
          fontWeight: bold ? 600 : 400,
          overflowWrap: 'anywhere',
        }}
      >
        {name}
      </Typography>
      <Typography variant={textVariant} sx={{ gridArea: 'labelled', ...NUMBER_SX }}>
        {labelled.toLocaleString()}
      </Typography>
      <Box sx={{ gridArea: 'bar', minWidth: 0, pl: nested ? NESTED_BAR_INDENT : 0 }}>
        <ShareBar labelled={labelled} low={low} scale={scale} />
      </Box>
      <Typography variant={textVariant} sx={{ gridArea: 'low', ...NUMBER_SX }}>
        {low.toLocaleString()}
      </Typography>
    </ButtonBase>
  );
}

function ShareBar({ labelled, low, scale }: { labelled: number; low: number; scale: number }) {
  if (labelled <= 0 || scale <= 0) return null;
  const width = Math.min(100, (labelled / scale) * 100);
  const lowShare = Math.min(100, (low / labelled) * 100);
  return (
    <Box
      aria-hidden
      sx={{ display: 'flex', height: 8, width: `${width}%`, minWidth: 3, bgcolor: BAR_FOG }}
    >
      <Box sx={{ width: `${lowShare}%`, bgcolor: 'common.black' }} />
    </Box>
  );
}
