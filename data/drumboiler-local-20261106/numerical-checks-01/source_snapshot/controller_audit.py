"""Independent Python replay of the Modelica controller, used offline only."""

from drumboiler_contract import ACTUATORS, TARGETS, KP, KI, COMMAND_BOUNDS, validate_input


def expected_control(request):
    validate_input(request)
    past = request["controller_memory"]
    previous_dt = request["start_seconds"] - past["last_decision_seconds"]
    commands, integrals, errors, modes = {}, {}, {}, {}
    for index, actuator in enumerate(ACTUATORS):
        error = request["setpoints"][TARGETS[index]] - request["reported_start"][TARGETS[index]]
        old_error = past["previous_error"][actuator]
        old_command = request["prior_commands"][actuator]
        lower, upper = COMMAND_BOUNDS[index]
        integral = past["integral"][actuator]
        outward = (old_command >= upper - 1e-9 and old_error > 0) or (old_command <= lower + 1e-9 and old_error < 0)
        if past["previous_auto"][actuator] and not outward:
            integral += KI[index] * old_error * previous_dt
        automatic = request["modes"][actuator] == "AUTO"
        if not automatic:
            output = request["manual_commands"][actuator]
            integral = output - KP[index] * error
        else:
            if not past["previous_auto"][actuator]:
                integral = old_command - KP[index] * error
            output = min(upper, max(lower, integral + KP[index] * error))
        commands[actuator], integrals[actuator], errors[actuator], modes[actuator] = output, integral, error, automatic
    return {"commands": commands, "controller_memory": {"integral": integrals, "previous_error": errors, "previous_auto": modes, "last_decision_seconds": request["start_seconds"]}}
