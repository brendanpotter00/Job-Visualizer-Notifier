import Box from '@mui/material/Box';
import ButtonBase from '@mui/material/ButtonBase';
import Typography from '@mui/material/Typography';
import type { EnrichmentSummary } from '../../../features/admin/adminApi';
import { FACET_LABELS } from '../../../constants/enrichment';
import { BAR_FOG, formatScore } from './enrichmentFormat';

interface CategoryLedgerProps {
  summary: EnrichmentSummary;
  /** The selected category slug; `undefined` means all categories. */
  selected: string | undefined;
  onSelect: (slug: string | undefined) => void;
}

interface LedgerRow {
  slug: string | undefined;
  name: string;
  labelled: number;
  lowConfidence: number;
}

// Name | labelled | bar | below threshold. On a phone the bar drops to its
// own line under the name so the numbers keep their width.
const GRID_SX = {
  display: 'grid',
  alignItems: 'center',
  columnGap: 2,
  gridTemplateColumns: {
    xs: '1fr 4.5rem 4.5rem',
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

/**
 * The per-category breakdown, which is also the list's filter: each row is a
 * toggle. Every bar is drawn on one scale (all labelled jobs), so a bar's
 * length is that category's share and its black part is the share the model
 * scored below the threshold.
 */
export function CategoryLedger({ summary, selected, onSelect }: CategoryLedgerProps) {
  const rows: LedgerRow[] = [
    {
      slug: undefined,
      name: 'All categories',
      labelled: summary.labelled,
      lowConfidence: summary.lowConfidence,
    },
    ...summary.categories.map((c) => ({
      slug: c.slug,
      name: FACET_LABELS[c.slug] ?? c.slug,
      labelled: c.labelled,
      lowConfidence: c.lowConfidence,
    })),
  ];
  const scale = summary.labelled;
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
        {rows.map((row) => {
          const isSelected = row.slug === selected;
          return (
            <ButtonBase
              key={row.slug ?? 'all'}
              aria-pressed={isSelected}
              onClick={() => onSelect(row.slug)}
              sx={{
                ...GRID_SX,
                rowGap: 0.75,
                width: '100%',
                px: 1.5,
                py: 1.25,
                textAlign: 'left',
                borderTop: 1,
                borderColor: 'divider',
                // Selected = a black rule on the left edge plus a grey fill, so
                // the active filter reads without relying on colour alone.
                boxShadow: isSelected ? 'inset 3px 0 0 #000' : 'none',
                bgcolor: isSelected ? 'background.paper' : 'transparent',
                '&:hover': { bgcolor: isSelected ? 'background.paper' : 'action.hover' },
                '&.Mui-focusVisible': { outline: '2px solid #000', outlineOffset: -2 },
              }}
            >
              <Typography
                variant="body1"
                sx={{ gridArea: 'name', fontWeight: isSelected ? 600 : 400 }}
              >
                {row.name}
              </Typography>
              <Typography variant="body1" sx={{ gridArea: 'labelled', ...NUMBER_SX }}>
                {row.labelled.toLocaleString()}
              </Typography>
              <Box sx={{ gridArea: 'bar', minWidth: 0 }}>
                <ShareBar labelled={row.labelled} low={row.lowConfidence} scale={scale} />
              </Box>
              <Typography variant="body1" sx={{ gridArea: 'low', ...NUMBER_SX }}>
                {row.lowConfidence.toLocaleString()}
              </Typography>
            </ButtonBase>
          );
        })}
      </Box>
    </Box>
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
