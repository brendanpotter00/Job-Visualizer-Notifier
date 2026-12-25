import { describe, it, expect, vi } from 'vitest';
import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { TimeWindowSelect } from '../../../../components/shared/filters/TimeWindowSelect';
import { TIME_WINDOWS } from '../../../../constants/filters';

describe('TimeWindowSelect', () => {
  it('renders with custom label', () => {
    render(<TimeWindowSelect value="30d" onChange={vi.fn()} label="Custom Time" />);
    expect(screen.getAllByText('Custom Time').length).toBeGreaterThan(0);
  });

  it('displays the current value label', () => {
    render(<TimeWindowSelect value="7d" onChange={vi.fn()} />);
    const combobox = screen.getByRole('combobox');
    expect(combobox).toHaveTextContent('7 days');
  });

  it('opens listbox on click and shows all options', async () => {
    const user = userEvent.setup();
    render(<TimeWindowSelect value="30d" onChange={vi.fn()} />);
    await user.click(screen.getByRole('combobox'));
    const listbox = await screen.findByRole('listbox');
    expect(within(listbox).getAllByRole('option')).toHaveLength(TIME_WINDOWS.length);
  });

  it('calls onChange with selected TimeWindow when option clicked', async () => {
    const onChange = vi.fn();
    const user = userEvent.setup();
    render(<TimeWindowSelect value="30d" onChange={onChange} />);
    await user.click(screen.getByRole('combobox'));
    const listbox = await screen.findByRole('listbox');
    await user.click(within(listbox).getByRole('option', { name: '7 days' }));
    expect(onChange).toHaveBeenCalledWith('7d');
  });

  it('offers an "All time" option that dispatches value "all"', async () => {
    const onChange = vi.fn();
    const user = userEvent.setup();
    render(<TimeWindowSelect value="30d" onChange={onChange} />);
    await user.click(screen.getByRole('combobox'));
    const listbox = await screen.findByRole('listbox');
    await user.click(within(listbox).getByRole('option', { name: 'All time' }));
    expect(onChange).toHaveBeenCalledWith('all');
  });
});
